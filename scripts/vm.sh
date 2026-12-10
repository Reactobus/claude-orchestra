#!/usr/bin/env bash
# vm.sh - run builds and tests on a remote Windows build machine over SSH. The machine has no git of its own.
# The source is scripts/vm.sh (git); a working copy under the state dir is replaced only through mv.
# Every agent gets its own workspace (a git worktree), so one agent's sync never switches another agent's HEAD:
#   VM_WS=<name>   required; by default the name of the current branch (git branch --show-current, "/" -> "-").
#   <work>\ws\<name>\              worktree of the machine's repository (only git objects and the venv are shared)
#   <work>\ws\.target\<name>\      its own CARGO_TARGET_DIR
#   <work>\ws\.rustlib\<name>\     its own built supporter_rs (PYTHONPATH), the shared venv is not touched
#   <work>\ws\.meta\<name>.*       .ref (branch and commit), .touch (last action), .rusttree (rust/ tree of the build)
#
#   vm.sh sync <branch|commit>  send the state (git pack over SSH) and checkout --detach in YOUR workspace;
#                               Rust is rebuilt if the rust/ tree changed (or the module is missing)
#   vm.sh run "<command>"       run in your workspace (venv first in PATH, PYTHONPATH=your .rustlib);
#                               before running it compares the rust/ tree and rebuilds your module if it changed
#   vm.sh build                 force a rebuild of your Rust module
#   vm.sh status                CPU/RAM load of the machine, workspaces (branch, commit, idle), processes with idle CPU, slots and queue
#                               and every job: JOB ws=<name> pid=N age_min=M log_idle_min=K (K -1 - no output\ folder)
#   vm.sh jobs                  only the JOB lines, one SSH call (stallwake.py polls with it, 0.10.41)
#   vm.sh clean <name>          remove the workspace: processes, worktree, .target, .rustlib, .meta, refs/vm/<name>
# Shared limit: at most 2 heavy actions (build, run, a Rust build inside sync) from ALL workspaces together.
#   Slots are an atomic mkdir <work>\ws\.slots\<1|2>, the owner is in owner.txt (ws, token, beat, started).
#   A waiter prints "vm.sh: remote machine busy (2/2: ...), waiting". The slot is released on exit (trap, INT/TERM too).
#   If the owner is dead (no heartbeat for 150 s, e.g. after kill -9) or older than VM_SLOT_MAX_MIN (60 min), the slot
#   is released and the processes of its job are killed. The heartbeat is a background loop of the owner every 30 s.
# Priority: by day 08:00-23:00 machine time - Idle (start /low), 4 cores (mask F), build with 2 jobs, pytest -n at
#   most 2; by night 23:00-08:00 - BelowNormal, 6 cores (mask 3F), 6 threads. Never above BelowNormal.
# VM_FULL=1/0 - manual override. Other people's processes are not touched. The exit code of run is the command's.
#   Models and other private user files are not copied to the machine.
# Orphans: the requester is the shell that started vm.sh (PPID at start). If it died or got parent 1, the wait in the
#   queue is dropped (checked on every poll, VM_SLOT_POLL), the run - by the heartbeat (30 s): the remote tree is
#   killed by token (slot_call kill), exit code 130, the line "requester died - wait dropped".
#   VM_WAIT_MAX (minutes, default 90) - ceiling of waiting for a place, exit code 124. A second run of the same VM_WS
#   while the first one waits or runs is refused at once (exit code 3, WSBUSY). Queue tails without a heartbeat for
#   150 s are dropped by the semaphore on acquire and status.
# Machine: VM_HOST=<user@address> or machines.build_host; VM_REPO_WIN - repository path on the machine;
#   VM_WORK_WIN or machines.build_user_dir - work folder on the machine (Windows, e.g. C:\work).
# Tests without a machine: VM_SSH/VM_SCP stubs replace ssh and scp, the semaphore runs locally through pwsh with VM_SLOT_ROOT.
set -u
KEY="${VM_KEY:-$HOME/.ssh/vm_worker}"
HOST="${VM_HOST:-$(bash "$(dirname "$0")/config.sh" get machines.build_host)}"   # machine address: VM_HOST or machines.build_host (empty - error)
# A host name never starts with "-" and has no spaces or shell characters: "-oProxyCommand=..." would be read by ssh as an option.
case "$HOST" in -*|*[!A-Za-z0-9.@:_-]*) echo "vm.sh: the machine address has invalid characters (no leading -, letters, digits, . @ : _ - only)" >&2; exit 2 ;; esac
[ -n "$HOST" ] || { echo "vm.sh: no remote machine set (machines.build_host in .claude/orchestra.json or VM_HOST)" >&2; exit 2; }
REPO_LOCAL="${VM_REPO_LOCAL:-${CLAUDE_PROJECT_DIR:-$PWD}}"   # the project's main copy on this machine
VMREPO="${VM_REPO_WIN:?set VM_REPO_WIN: the repository path on the remote machine (Windows)}"
WORK_WIN="${VM_WORK_WIN:-$(bash "$(dirname "$0")/config.sh" get machines.build_user_dir)}"
[ -n "$WORK_WIN" ] || { echo "vm.sh: no work folder set on the machine (machines.build_user_dir or VM_WORK_WIN)" >&2; exit 2; }
WSROOT="$WORK_WIN\ws"
WORK_FWD="${WORK_WIN//\\//}"                              # the same folder with / for scp (C:\work -> C:/work)
CRATE="${VM_RUST_CRATE:-rust/supporter_rs}"               # the Rust crate built for the workspace (path in the repository)
# VM_SSH / VM_SCP - stubs for tests: the given program is called instead of ssh and scp
if [ -n "${VM_SSH:-}" ]; then SSH=("$VM_SSH"); else SSH=(ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=15 "$HOST"); fi
if [ -n "${VM_SCP:-}" ]; then SCP=("$VM_SCP" -q); else SCP=(scp -q -i "$KEY" -o BatchMode=yes); fi
TMP="${TMPDIR:-/tmp}"
# Requester: the shell that started vm.sh. If it died or became a child of 1 - an orphan: the wait and the run are dropped.
VM_OWNER=$PPID
owner_gone() {
  local cur
  cur=$(cat "/proc/$$/ppid" 2>/dev/null) || return 1    # no /proc - unknown, do not drop
  [ -n "$cur" ] || return 1
  # same parent as at start, also when it is 1: Git Bash started from PowerShell or Python on Windows has ppid 1 all along
  [ "$cur" = "$VM_OWNER" ] && return 1
  return 0
}

vmx() { "${SSH[@]}" "$1"; }                       # a cmd.exe command
vmx_u() { vmx "$1" | iconv -f cp866 -t utf-8 2>/dev/null || true; }

# Workspace name: VM_WS, else the current branch, else (for sync) the branch argument. Only [A-Za-z0-9._-].
WS=""
ws_resolve() {
  local n="${VM_WS:-}" fb="${1:-}"
  [ -n "$n" ] || n=$(git -C "$PWD" branch --show-current 2>/dev/null || true)
  if [ -z "$n" ] && [ -n "$fb" ] && git -C "$REPO_LOCAL" show-ref -q --verify "refs/heads/$fb" 2>/dev/null; then n="$fb"; fi
  n=$(printf '%s' "$n" | tr '/ ' '--')
  if ! [[ "$n" =~ ^[A-Za-z0-9_-][A-Za-z0-9._-]*$ ]]; then
    echo "vm.sh: no workspace set. Set VM_WS=<name> (usually the name of your branch): VM_WS=<branch> vm.sh ..." >&2
    exit 2
  fi
  WS="$n"
  WSD="$WSROOT\\$WS"; TGT="$WSROOT\\.target\\$WS"; RL="$WSROOT\\.rustlib\\$WS"; META="$WSROOT\\.meta\\$WS"
}

# Is it night on the machine (23:00-08:00 its time), or VM_FULL=1/0.
night() {
  [ -n "${VM_FULL:-}" ] && { [ "$VM_FULL" = 1 ]; return; }
  local h; h=$("${SSH[@]}" "powershell -NoProfile -Command (Get-Date).Hour" 2>/dev/null | tr -dc '0-9')
  [[ "$h" =~ ^[0-9]+$ ]] && { [ "$h" -ge 23 ] || [ "$h" -lt 8 ]; }
}
# Semaphore of the machine; the script runs on the machine: acquire|beat|release|status. Only double quotes inside.
SLOTPS='param([string]$Action, [string]$Ws = "x", [string]$Token = "x", [int]$Max = 60, [int]$Limit = 2)
$ErrorActionPreference = "SilentlyContinue"
$root = if ($env:VM_SLOT_ROOT) { $env:VM_SLOT_ROOT } else { "@WORK@\ws\.slots" }
$qd = "$root\queue"
New-Item -ItemType Directory -Force -Path $qd | Out-Null
function Read-Kv($f) { $h = @{}; if (Test-Path $f) { foreach ($l in Get-Content $f) { $p = $l -split "=", 2; if ($p.Count -eq 2) { $h[$p[0]] = $p[1] } } }; return $h }
function Secs($t) { if (-not $t) { return 99999 }; return ((Get-Date) - [datetime]$t).TotalSeconds }
function Dead($d) {
  $o = Read-Kv "$d\owner.txt"
  if (-not $o.token) { return (((Get-Date) - (Get-Item $d).CreationTime).TotalSeconds -gt 120) }
  # the run limit comes from the owner record (written at acquire), not from the limit of whoever asks: a longer run is not dead
  $lim = if ($o.max) { [int]$o.max } else { $Max }
  return ((Secs $o.beat) -gt 150 -or (Secs $o.started) -gt ($lim * 60))
}
# heartbeat of a queue entry: beat (updated on every poll of the waiter), old entries have since
function QBeat($f) { $k = Read-Kv $f; if ($k.beat) { return (Secs $k.beat) }; return (Secs $k.since) }
function Kill-Token($t) {
  if (-not $t) { return }
  # do not touch semaphore calls (-Action) and the cmd of the ssh session where they are recorded: otherwise taskkill /T kills the semaphore itself before release
  foreach ($p in @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*$t*" -and $_.CommandLine -notlike "*-Action*" -and $_.ProcessId -ne $PID })) { & taskkill /PID $p.ProcessId /T /F | Out-Null }
}
$now = (Get-Date).ToString("o")
if ($Action -eq "kill") {
  # remove the remote job tree by token (orphan, Ctrl+C) and the own entry: slot and queue
  Kill-Token $Token
  foreach ($n in 1..$Limit) { $o = Read-Kv "$root\$n\owner.txt"; if ($o.token -eq $Token) { Remove-Item -Recurse -Force "$root\$n" } }
  Remove-Item -Force "$qd\$Token.txt" -ErrorAction SilentlyContinue
  "KILLED"; exit 0
}
if ($Action -eq "acquire") {
  foreach ($q in @(Get-ChildItem $qd -Filter *.txt)) { if ((QBeat $q.FullName) -gt 150) { Remove-Item -Force $q.FullName } }
  # one wait or run per workspace: another token with the same ws in the queue or in a slot - refused at once
  foreach ($q in @(Get-ChildItem $qd -Filter *.txt)) { $k = Read-Kv $q.FullName
    if ($k.ws -eq $Ws -and $q.BaseName -ne $Token) { "WSBUSY token=$($q.BaseName)"; exit 3 } }
  foreach ($n in 1..$Limit) { $d = "$root\$n"
    if (Test-Path $d) { $o = Read-Kv "$d\owner.txt"
      if ($o.ws -eq $Ws -and $o.token -ne $Token -and -not (Dead $d)) { "WSBUSY token=$($o.token)"; exit 3 } } }
  foreach ($n in 1..$Limit) {
    $d = "$root\$n"
    if (Test-Path $d) {
      if (-not (Dead $d)) { continue }
      $o = Read-Kv "$d\owner.txt"; Kill-Token $o.token; Remove-Item -Recurse -Force $d
    }
    try { New-Item -ItemType Directory -Path $d -ErrorAction Stop | Out-Null } catch { continue }
    Set-Content -Path "$d\owner.txt" -Encoding ASCII -Value @("ws=$Ws", "token=$Token", "beat=$now", "started=$now", "max=$Max")
    Remove-Item -Force "$qd\$Token.txt" -ErrorAction SilentlyContinue
    "OK $n"; exit 0
  }
  # since is updated on every poll, as in the previous version (old clients drop tails by since); first - the start of the wait
  $first = (Read-Kv "$qd\$Token.txt").first; if (-not $first) { $first = $now }
  Set-Content -Path "$qd\$Token.txt" -Encoding ASCII -Value @("ws=$Ws", "token=$Token", "first=$first", "since=$now", "beat=$now")
  $who = foreach ($n in 1..$Limit) { "$n=" + (Read-Kv "$root\$n\owner.txt").ws }
  "BUSY " + ($who -join " ")
  exit 1
}
if ($Action -eq "beat") {
  foreach ($n in 1..$Limit) { $f = "$root\$n\owner.txt"; $o = Read-Kv $f
    if ($o.token -eq $Token) { Set-Content -Path $f -Encoding ASCII -Value @("ws=$($o.ws)", "token=$Token", "beat=$now", "started=$($o.started)", "max=$(if ($o.max) { $o.max } else { $Max })") } }
  "BEAT"; exit 0
}
if ($Action -eq "release") {
  foreach ($n in 1..$Limit) { $o = Read-Kv "$root\$n\owner.txt"; if ($o.token -eq $Token) { Remove-Item -Recurse -Force "$root\$n" } }
  Remove-Item -Force "$qd\$Token.txt" -ErrorAction SilentlyContinue
  "RELEASED"; exit 0
}
if ($Action -eq "status") {
  foreach ($n in 1..$Limit) {
    $d = "$root\$n"
    if (Test-Path $d) { $o = Read-Kv "$d\owner.txt"; $st = "busy"; if (Dead $d) { $st = "DEAD" }
      "SLOT $n $st ws=$($o.ws) run_min=$([int]((Secs $o.started) / 60)) beat_s=$([int](Secs $o.beat))" }
    else { "SLOT $n free" }
  }
  # queue tails: an entry without a heartbeat for over 150 s has no waiter, drop it
  foreach ($q in @(Get-ChildItem $qd -Filter *.txt)) { if ((QBeat $q.FullName) -gt 150) { Remove-Item -Force $q.FullName } }
  foreach ($q in @(Get-ChildItem $qd -Filter *.txt)) { $k = Read-Kv $q.FullName; "QUEUE ws=$($k.ws) wait_s=$([int](Secs $(if ($k.first) { $k.first } else { $k.since }))) beat_s=$([int](QBeat $q.FullName))" }
  exit 0
}
'

# Upload the semaphore to the machine under the name $1 (SLOTR - its path there).
slot_upload() {
  local f="$TMP/vmslot_$$.ps1"
  printf '%s\n' "${SLOTPS//@WORK@/"$WORK_WIN"}" > "$f"
  vmx "if not exist $WORK_WIN\\run mkdir $WORK_WIN\\run" >/dev/null 2>&1
  "${SCP[@]}" "$f" "$HOST:$WORK_FWD/run/$1"; local rc=$?; rm -f "$f"
  [ $rc -eq 0 ] || return 1
  SLOTR="$WORK_WIN\\run\\$1"
}
# Semaphore call: $1 = action, $2 = token. Output - one line (OK/BUSY/BEAT/RELEASED/SLOT...).
slot_call() {
  "${SSH[@]}" "powershell -NoProfile -ExecutionPolicy Bypass -File $SLOTR -Action $1 -Ws ${WS:-x} -Token ${2:-x} -Max ${VM_SLOT_MAX_MIN:-60}" | tr -d '\r'
}
# Take a slot, wait for a free one (prints a "waiting" line). $1 = token. Exit code 96 - the machine does not answer 10 times in a row.
# The wait is bound to the requester: if it died or became an orphan, the queue entry is dropped;
# a wait longer than VM_WAIT_MAX minutes (default 90; VM_WAIT_MAX_SEC - seconds, for tests) ends with an error.
# A token of another run of the same workspace - refused at once (exit code 3): one wait or run per workspace.
slot_take() {
  local out fails=0 t0 max
  t0=$(date +%s); max=${VM_WAIT_MAX_SEC:-$(( ${VM_WAIT_MAX:-90} * 60 ))}
  while :; do
    if owner_gone; then
      slot_call release "$1" >/dev/null 2>&1
      echo "vm.sh: requester died - wait dropped" >&2; return 130
    fi
    if [ $(( $(date +%s) - t0 )) -ge "$max" ]; then
      slot_call release "$1" >/dev/null 2>&1
      echo "vm.sh: waiting for a place longer than VM_WAIT_MAX (${VM_WAIT_MAX:-90} min) - dropped, the remote machine is busy" >&2; return 124
    fi
    out=$(slot_call acquire "$1" 2>/dev/null | tr -d '\r' | grep -E '^(OK|BUSY|WSBUSY)' | head -1)
    case "$out" in
      OK*) return 0 ;;
      WSBUSY*)
        local other="${out#WSBUSY token=}"
        local opid; opid=$(printf '%s' "$other" | sed -E 's/.*__job_([0-9]+)_[0-9]+$/\1/')
        echo "vm.sh: workspace $WS already has a wait/run, pid ${opid:-?} (token $other): the second start is refused" >&2
        return 3 ;;
      BUSY*) echo "vm.sh: remote machine busy (2/2: ${out#BUSY }), waiting" >&2; fails=0 ;;
      *) fails=$((fails + 1)); echo "vm.sh: the remote machine did not answer while taking a slot ($fails/10)" >&2
         [ "$fails" -ge 10 ] && return 96 ;;
    esac
    sleep "${VM_SLOT_POLL:-20}"
  done
}
# Background heartbeat of the owner: while the calling shell is alive, updates the slot's beat every 30 s.
# If the requester died or became an orphan - a flag file and removal of the remote job tree by token (as on Ctrl+C).
slot_hb() {
  local me=$$
  while sleep 30; do
    kill -0 "$me" 2>/dev/null || break
    if owner_gone; then : > "$TMP/vm_orphan_$me"; slot_call kill "$1" >/dev/null 2>&1; break; fi
    slot_call beat "$1" >/dev/null 2>&1
  done
}
# Free the slot (stop the heartbeat). A run is going (JOB_ACTIVE) - remove its remote tree; otherwise only slot/queue.
slot_free() {
  [ -n "${SLOT_HB:-}" ] && kill "$SLOT_HB" 2>/dev/null
  SLOT_HB=""
  if [ -n "${SLOT_TOK:-}" ] && [ -n "${SLOTR:-}" ]; then
    if [ -n "${JOB_ACTIVE:-}" ]; then slot_call kill "$SLOT_TOK" >/dev/null 2>&1
    else slot_call release "$SLOT_TOK" >/dev/null 2>&1; fi
  fi
  JOB_ACTIVE=""
  SLOT_TOK=""
  if [ -n "${SLOTR:-}" ]; then "${SSH[@]}" "del $SLOTR" >/dev/null 2>&1; fi
  SLOTR=""
}

# Run a job file on the machine under a slot. $1 = local .cmd with the body.
# The body goes in a nested cmd /c, the exit code is written to a file (start /wait does not pass it on).
# The job name starts with the workspace name: status finds the agent's processes by it.
run_job() {
  local f="$1" id="${WS}__job_$$_$RANDOM" rc
  slot_upload "slot_$$.ps1" || return 99
  SLOT_TOK="$id"
  trap 'slot_free; exit 130' INT TERM HUP
  trap slot_free EXIT
  slot_take "$id"; rc=$?
  if [ "$rc" -ne 0 ]; then slot_free; trap - EXIT INT TERM HUP; return $rc; fi
  slot_hb "$id" & SLOT_HB=$!
  JOB_ACTIVE=1
  run_job_body "$f" "$id"; rc=$?
  JOB_ACTIVE=""
  if [ -f "$TMP/vm_orphan_$$" ]; then
    rm -f "$TMP/vm_orphan_$$"; echo "vm.sh: requester died - wait dropped" >&2; rc=130
  fi
  slot_free; trap - EXIT INT TERM HUP
  return $rc
}
run_job_body() {
  local f="$1" id="$2" rc pr aff=F
  if night; then
    pr=/belownormal; aff=3F; sed -i 's/_THREADS=4/_THREADS=6/; s/JOBS=4/JOBS=6/' "$f"
    echo "vm.sh: workspace $WS, night: priority BelowNormal, cores $aff" >&2
  else
    pr=/low; sed -i 's/JOBS=4/JOBS=2/; s/\(pytest[^&|]*\) -n \(auto\|[3-9]\|[1-9][0-9][0-9]*\)/\1 -n 2/' "$f"
    echo "vm.sh: workspace $WS, day: priority Idle, cores $aff, build with 2 jobs, pytest -n at most 2" >&2
  fi
  "${SCP[@]}" "$f" "$HOST:$WORK_FWD/run/$id.cmd" || return 99
  local W="$WORK_WIN\\run\\" w="$TMP/vmwrap_$$.cmd"
  # 582: the output streams to the caller line by line and is also kept in <ws>\output\job.log (vm.sh jobs reads its
  # idle time). The tee script runs the job and passes each line on at once: the lockq watcher counts a silent job as
  # hung (queue.stall_min), so there is no buffering. UTF-8 both ways (the job has chcp 65001).
  local tee="$TMP/vmtee_$$.ps1"
  cat > "$tee" <<'TEEPS'
param([string]$Job, [string]$Log)
# the pid of this script is the job's pid for vm.sh jobs (no CIM: the bot account is denied Win32_Process)
[IO.File]::WriteAllText([IO.Path]::ChangeExtension($Job, 'pid'), [string]$PID)
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$enc = New-Object Text.UTF8Encoding $false
$dir = Split-Path -Parent $Log
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
[IO.File]::WriteAllText($Log, '', $enc)
& cmd.exe /c $Job 2>&1 | ForEach-Object {
  $t = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { [string]$_ }
  $t
  [IO.File]::AppendAllText($Log, $t + [Environment]::NewLine, $enc)
}
exit $LASTEXITCODE
TEEPS
  "${SCP[@]}" "$tee" "$HOST:$WORK_FWD/run/$id.tee.ps1"; rm -f "$tee"
  { echo "@powershell -NoProfile -ExecutionPolicy Bypass -File \"${W}${id}.tee.ps1\" \"${W}${id}.cmd\" \"$WSD\\output\\job.log\""; echo "@echo %errorlevel% > ${W}${id}.rc"; } | sed 's/$/\r/' > "$w"
  "${SCP[@]}" "$w" "$HOST:$WORK_FWD/run/$id.w.cmd"; rm -f "$w"
  "${SSH[@]}" "start \"\" /b /wait $pr /affinity $aff cmd /c ${W}${id}.w.cmd"
  rc=$("${SSH[@]}" "type ${W}${id}.rc" 2>/dev/null | tr -d '\r\n ')
  "${SSH[@]}" "del ${W}${id}.cmd ${W}${id}.w.cmd ${W}${id}.tee.ps1 ${W}${id}.pid ${W}${id}.rc" >/dev/null 2>&1
  [[ "$rc" =~ ^[0-9]+$ ]] || rc=98
  return $((rc & 255))
}
mkjob() {  # $1 = file, $2 = command; in the workspace $WS
  cat > "$1" <<JOBEOF
@echo off
chcp 65001 >nul
set "PATH=$VMREPO\\.venv\\Scripts;%USERPROFILE%\\.cargo\\bin;%PATH%"
set VIRTUAL_ENV=$VMREPO\\.venv
set CARGO_TARGET_DIR=$TGT
set PYTHONPATH=$RL
set RAYON_NUM_THREADS=4
set CARGO_BUILD_JOBS=4
set NUMBA_NUM_THREADS=4
set OMP_NUM_THREADS=4
set OPENBLAS_NUM_THREADS=4
set MKL_NUM_THREADS=4
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist $WSD\\. (echo vm.sh: workspace $WS missing, run sync first & exit /b 97)
if not exist $WSROOT\\.meta mkdir $WSROOT\\.meta
echo.> $META.touch
cd /d $WSD
$2
set VM_RC=%errorlevel%
echo.> $META.touch
exit /b %VM_RC%
JOBEOF
  sed -i 's/$/\r/' "$1"
}

# Build your own Rust module: a wheel into a temp folder, extract it into your .rustlib; the venv is not touched.
BUILDPY='
import shutil, subprocess, sys, tempfile, zipfile
from pathlib import Path
ws, rl, tree, mark, crate = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]), sys.argv[5]
with tempfile.TemporaryDirectory(prefix="srs-") as wh:
    r = subprocess.run([sys.executable, "-m", "maturin", "build", "--release", "-i", sys.executable, "-o", wh],
                       cwd=ws / crate)
    if r.returncode:
        sys.exit(r.returncode)
    wheel = next(Path(wh).glob("supporter_rs-*.whl"))
    dst = rl / "supporter_rs"
    shutil.rmtree(dst, ignore_errors=True)
    if any(dst.glob("*.pyd")):
        sys.exit("module %s is in use by a process: wait or run vm.sh clean" % dst)
    with zipfile.ZipFile(wheel) as z:
        z.extractall(rl, [m for m in z.namelist() if m.startswith("supporter_rs/")])
mark.write_text(tree)
print("Module:", dst)
'

cmd_build() {
  ws_resolve
  vmx "if not exist $WORK_WIN\\run mkdir $WORK_WIN\\run" >/dev/null 2>&1
  local j="$TMP/vmjob_$$.cmd" py="$TMP/vmbuild_$$.py" tree
  tree=$(vmx "cd /d $WSD && git rev-parse HEAD:$CRATE" | tr -d '\r\n ')
  [[ "$tree" =~ ^[0-9a-f]{40}$ ]] || { echo "vm.sh: workspace $WS does not exist or has no $CRATE: run sync first" >&2; return 2; }
  printf '%s\n' "$BUILDPY" > "$py"
  "${SCP[@]}" "$py" "$HOST:$WORK_FWD/run/buildws_$WS.py"; rm -f "$py"
  mkjob "$j" "if not exist $RL mkdir $RL
python $WORK_WIN\\run\\buildws_$WS.py $WSD $RL $tree $META.rusttree $CRATE"
  run_job "$j"; local rc=$?; rm -f "$j"; return $rc
}

# Rebuild only if the rust/ tree changed (or the module is missing). Called from sync and run.
ensure_rust() {
  local cur built pyd
  cur=$(vmx "cd /d $WSD && git rev-parse HEAD:$CRATE" | tr -d '\r\n ')
  built=$(vmx "type $META.rusttree 2>nul" | tr -d '\r\n ')
  pyd=$(vmx "dir /b $RL\\supporter_rs\\*.pyd 2>nul" | tr -d '\r')
  if [ "$cur" != "$built" ] || [ -z "$pyd" ]; then echo "Rust[$WS]: rebuilding"; cmd_build; return $?; fi
  echo "Rust[$WS]: unchanged"
}

cmd_sync() {
  [ $# -eq 1 ] || { echo "usage: VM_WS=<name> vm.sh sync <branch|commit>" >&2; exit 2; }
  ws_resolve "$1"
  vmx "(if not exist $WORK_WIN\\run mkdir $WORK_WIN\\run) & (if not exist $WSROOT\\.meta mkdir $WSROOT\\.meta)" >/dev/null 2>&1
  local sha base old have
  # the reference is looked up first in the caller's own working copy, then in the main copy
  sha=$(git -C "$PWD" rev-parse --verify -q "$1^{commit}" 2>/dev/null) || sha=$(git -C "$REPO_LOCAL" rev-parse --verify "$1^{commit}") || exit 2
  old=$(vmx "cd /d $VMREPO && git rev-parse refs/vm/$WS" 2>/dev/null | tr -d '\r')
  [[ "$old" =~ ^[0-9a-f]{40}$ ]] || old=""
  have=$(vmx "if exist $WSD\\.git (echo yes)" | tr -d '\r\n ')
  if [ "$old" = "$sha" ] && [ "$have" = yes ]; then echo "vm[$WS] is already at $sha"; else
    base=""; [ -n "$old" ] && git -C "$REPO_LOCAL" cat-file -e "$old^{commit}" 2>/dev/null && base="$old"
    if [ -n "$base" ]; then printf '%s\n^%s\n' "$sha" "$base"; else printf '%s\n' "$sha"; fi \
      | git -C "$REPO_LOCAL" pack-objects --revs --stdout -q > "$TMP/vm_sync_$$.pack" || exit 3
    "${SCP[@]}" "$TMP/vm_sync_$$.pack" "$HOST:$WORK_FWD/sync_$WS.pack" || exit 4
    rm -f "$TMP/vm_sync_$$.pack"
    vmx "cd /d $VMREPO && git index-pack --stdin --fix-thin < $WORK_WIN\\sync_$WS.pack >nul && del $WORK_WIN\\sync_$WS.pack" || exit 5
    # refs/vm/<name> moves only after a successful checkout: otherwise a repeated sync would think it is already at $sha
    if [ "$have" = yes ]; then
      vmx "cd /d $WSD && git checkout -q --detach $sha" || { echo "vm[$WS]: checkout $sha failed (dirty workspace tree?); refs/vm not moved" >&2; exit 6; }
    else
      vmx "cd /d $VMREPO && git worktree prune & git worktree add -q --detach $WSD $sha" || { echo "vm[$WS]: creating the workspace at $sha failed; refs/vm not moved" >&2; exit 6; }
    fi
    vmx "cd /d $VMREPO && git update-ref refs/vm/$WS $sha" || exit 5
    echo "vm[$WS]: $sha"
  fi
  echo "$1 $sha" > "$TMP/vm_ref_$$.txt"; "${SCP[@]}" "$TMP/vm_ref_$$.txt" "$HOST:$WORK_FWD/ws/.meta/$WS.ref"; rm -f "$TMP/vm_ref_$$.txt"
  ensure_rust
}

cmd_run() {
  [ $# -ge 1 ] || { echo "usage: VM_WS=<name> vm.sh run \"<command>\"" >&2; exit 2; }
  ws_resolve
  ensure_rust || exit $?
  vmx "if not exist $WORK_WIN\\run mkdir $WORK_WIN\\run" >/dev/null 2>&1
  local j="$TMP/vmjob_$$.cmd"; mkjob "$j" "$*"
  run_job "$j"; local rc=$?; rm -f "$j"; exit $rc
}

# Job lines: a job is the cmd /c wrapper of run_job (<ws>__job_<pid>_<rand>.w.cmd). Its age is the process age; the log is
# the newest file under <work>\ws\<ws>\output (the project keeps its logs there), -1 if there is none.
JOBPS='$ErrorActionPreference = "SilentlyContinue"
$ProgressPreference = "SilentlyContinue"
$now = Get-Date
foreach ($f in @(Get-ChildItem "@WORK@\run\*__job_*.pid" -ErrorAction SilentlyContinue)) {
  $pid2 = [int](Get-Content $f.FullName -TotalCount 1)
  $p = Get-Process -Id $pid2 -ErrorAction SilentlyContinue
  if (-not $p -or $p.ProcessName -notlike "powershell*") { continue }
  $ws = [regex]::Match($f.Name, "^(.+?)__job_").Groups[1].Value
  $lg = Get-ChildItem "@WORK@\ws\$ws\output" -Recurse -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
  $logIdle = if ($lg) { [int](($now - $lg.LastWriteTime).TotalMinutes) } else { -1 }
  "JOB ws=$ws pid=$($p.Id) age_min=$([int](($now - $p.StartTime).TotalMinutes)) log_idle_min=$logIdle"
}
"JOBS at $($now.ToString("s")) job_pid_files=$(@(Get-ChildItem "@WORK@\run\*__job_*.pid" -ErrorAction SilentlyContinue).Count)"'

cmd_jobs() {  # one SSH call: the job lines only (no scp, no slot files)
  local body enc
  body="${JOBPS//@WORK@/"$WORK_WIN"}"
  enc=$(printf '%s' "$body" | iconv -t UTF-16LE | base64 -w0)
  vmx "powershell -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand $enc" | iconv -f cp866 -t utf-8 2>/dev/null
}

cmd_status() {
  local f="$TMP/vm_status_$$.ps1"
  cat > "$f.raw" <<'PS'
$ErrorActionPreference = 'SilentlyContinue'
$l = (Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average
$o = Get-CimInstance Win32_OperatingSystem
$u = [math]::Round(($o.TotalVisibleMemorySize - $o.FreePhysicalMemory) / $o.TotalVisibleMemorySize * 100)
"CPU $l%  RAM $u%  free RAM $([math]::Round($o.FreePhysicalMemory/1MB,1)) GB"
$now = Get-Date
$all = Get-CimInstance Win32_Process
$ours = $all | Where-Object { $_.CommandLine -like '*@WORK@\*' -and $_.ProcessId -ne $PID -and $_.CommandLine -notlike '*status_*.ps1*' }
$sf = '@WORK@\run\cpu.json'
$st = @{}
if (Test-Path $sf) { (Get-Content $sf -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $st[$_.Name] = $_.Value } }
$new = @{}
function Idle($p) {
  $cpu = (Get-Process -Id $p.ProcessId).CPU
  $prev = $st["$($p.ProcessId)"]
  if ($prev -and $prev.cpu -eq $cpu) { $t = [datetime]$prev.t } else { $t = $now }
  $new["$($p.ProcessId)"] = @{ cpu = $cpu; t = $t.ToString('o') }
  [int](($now - $t).TotalMinutes)
}
function Kids($ids) {
  $set = [System.Collections.Generic.HashSet[int]]::new()
  foreach ($i in $ids) { [void]$set.Add([int]$i) }
  do { $c = $set.Count
    foreach ($p in $all) { if ($set.Contains([int]$p.ParentProcessId)) { [void]$set.Add([int]$p.ProcessId) } }
  } while ($set.Count -ne $c)
  $set
}
$wsroot = '@WORK@\ws'
$owned = @{}
if (Test-Path $wsroot) {
  Get-ChildItem $wsroot -Directory | Where-Object { $_.Name -notlike '.*' } | ForEach-Object {
    $n = $_.Name
    $roots = $ours | Where-Object { $_.CommandLine -like "*@WORK@\run\${n}__*" -or $_.CommandLine -like "*$wsroot\$n\*" -or $_.CommandLine -like "*$wsroot\$n" } | ForEach-Object { $_.ProcessId }
    $ids = if ($roots) { Kids $roots } else { @() }
    foreach ($i in $ids) { $owned["$i"] = $n }
    $touch = Get-Item "$wsroot\.meta\$n.touch"
    $when = if ($touch) { $touch.LastWriteTime } else { $_.LastWriteTime }
    $ref = (Get-Content "$wsroot\.meta\$n.ref" -TotalCount 1)
    $cnt = @($ids | Where-Object { $_ -ne $PID }).Count
    "WS $n ref=[$ref] idle_min=$([int](($now - $when).TotalMinutes)) procs=$cnt"
  }
}
$n = 0
foreach ($p in $ours) {
  $n++
  $ws = if ($owned.ContainsKey("$($p.ProcessId)")) { $owned["$($p.ProcessId)"] } else { '-' }
  $cl = "$($p.CommandLine)"; if ($cl.Length -gt 70) { $cl = $cl.Substring(0, 70) }
  "PROC ws=$ws pid=$($p.ProcessId) $($p.Name) cpu_idle_min=$(Idle $p) :: $cl"
}
if (-not $n) { "no our processes" }
$new | ConvertTo-Json | Set-Content $sf
PS
body=$(cat "$f.raw"); body="$body"$'\n'"$JOBPS"; printf '%s\n' "${body//@WORK@/"$WORK_WIN"}" > "$f"; rm -f "$f.raw"
  vmx "if not exist $WORK_WIN\run mkdir $WORK_WIN\run" >/dev/null 2>&1
  "${SCP[@]}" "$f" "$HOST:$WORK_FWD/run/status_$$.ps1"; rm -f "$f"
  vmx "powershell -NoProfile -ExecutionPolicy Bypass -File $WORK_WIN\run\status_$$.ps1 & del $WORK_WIN\run\status_$$.ps1" | iconv -f cp866 -t utf-8 2>/dev/null
  vmx "cd /d $VMREPO && git log --oneline -1"
  if slot_upload "slot_st_$$.ps1"; then
    echo "slots of the remote machine (limit 2, owner and heartbeat idle):"; slot_call status
    "${SSH[@]}" "del $SLOTR" >/dev/null 2>&1; SLOTR=""
  fi
}

cmd_clean() {
  [ $# -eq 1 ] || { echo "usage: vm.sh clean <name>" >&2; exit 2; }
  VM_WS="$1" ws_resolve
  local py="$TMP/vmclean_$$.py"
  cat > "$py" <<'PYC'
import os, shutil, subprocess, sys
from pathlib import Path
ws = sys.argv[1]
root = Path(sys.argv[3])
base = Path(sys.argv[2])
work = sys.argv[4]  # the work folder on the machine: the filter must hold its full path, not an empty variable
d = root / ws
ps = (
    "$ws='%s';$w='%s';$all=Get-CimInstance Win32_Process;"
    "$r=$all|?{$_.CommandLine -like \"*$w\\run\\${ws}__*\" -or $_.CommandLine -like \"*$w\\ws\\$ws\\*\"}|%%{$_.ProcessId};"
    "$s=@{};foreach($i in $r){$s[[int]$i]=1};"
    "do{$c=$s.Count;foreach($p in $all){if($s.ContainsKey([int]$p.ParentProcessId)){$s[[int]$p.ProcessId]=1}}}while($s.Count -ne $c);"
    "$s.Keys|?{$_ -ne $PID}|%%{$_}"
) % (ws, work)
out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout.split()
me = str(os.getpid())
for pid in out:
    if pid != me:
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
if d.exists():
    subprocess.run(["git", "worktree", "remove", "--force", str(d)], cwd=base, capture_output=True)
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=base)
for p in (root / ".target" / ws, root / ".rustlib" / ws):
    shutil.rmtree(p, ignore_errors=True)
for p in (root / ".meta").glob(ws + ".*"):
    p.unlink(missing_ok=True)
subprocess.run(["git", "update-ref", "-d", "refs/vm/" + ws], cwd=base)
left = [str(p) for p in (d, root / ".target" / ws, root / ".rustlib" / ws) if p.exists()]
print("processes killed: %d; left: %s" % (len(out), left or "nothing"))
sys.exit(1 if left else 0)
PYC
  "${SCP[@]}" "$py" "$HOST:$WORK_FWD/run/clean_$$.py"; rm -f "$py"
  vmx "set PYTHONUTF8=1& $VMREPO\\.venv\\Scripts\\python.exe $WORK_WIN\\run\\clean_$$.py $WS \"$VMREPO\" \"$WSROOT\" \"$WORK_WIN\" & del $WORK_WIN\\run\\clean_$$.py"
}

case "${1:-}" in
  sync) shift; cmd_sync "$@" ;;
  run) shift; cmd_run "$@" ;;
  status) cmd_status ;;
  jobs) cmd_jobs ;;
  build) cmd_build ;;
  clean) shift; cmd_clean "$@" ;;
  *) sed -n 2,20p "$0"; exit 2 ;;
esac
