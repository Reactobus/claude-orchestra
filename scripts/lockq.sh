#!/bin/bash
# Queue for heavy runs. Kept outside git in the state dir: replace the working copy ONLY by mv of a new copy.
# Works on Windows (Git Bash + PowerShell 7), Linux and macOS; what differs between them is in lockq_plat.sh.
#   run <name> take|q <minutes> "<what>" [--port N] [--progress PATH] -- <command...>
#                          - RECOMMENDED: takes the lock (take) or a slot (q), runs the command, always releases
#                            (also on failure). Past <minutes>, or without CPU growth for 10 min, the watcher kills
#                            the process tree and releases. Exit code is the command's. --port N: the command waits
#                            for a server on port N started outside run (page_check); its CPU is counted too.
#                            --progress PATH: a file or a folder the command writes; if its size and mtimes do not
#                            change for LQ_STALL_S (queue.stall_min, 20 min) the tree is killed as in a hang.
#   take <name> "<what>"   - EXCLUSIVE: timing measurements, profiles. Release with: release <name>.
#   qtake <name> "<what>"  - SLOT: figure runs, pytest, Rust builds. As many slots as the machine allows (below).
#                            Release with: qrelease <name>.
#                            take/qtake without run: the holder is the calling process; ceiling LQ_MAX_MIN (40) min.
#   join <name>            - join the end of the queue.   status - who holds and who waits.
# Watcher: every waiter checks the holders once a minute: ceiling exceeded; tree root died (run only); CPU of a live
# tree grew by less than 3 s in 10 min; output given by --progress did not change for LQ_STALL_S. Then the tree is
# killed (taskkill /T /F, or kill of every descendant), release, a WATCHDOG line in run.log and alerts.log.
# Queue stall (alert only, nothing is killed): entries wait and nobody got a slot or the lock for LQ_QSTALL_S (1800) s;
# a QUEUE STALL line in alerts.log at most every LQ_QSTALL_EVERY_S (1800) s, with the holder and whether its output grows.
# Slots by load: the first in the queue measures the load when it asks for a slot (lq_load: load as in Task
# Manager on Windows, /proc/stat on Linux, top on macOS; mean over 10 s). A slot is granted if CPU < LQ_CPU_ADMIT (queue.slots.cpu_max_pct, 80) %, memory <
# LQ_RAM_ADMIT (queue.slots.mem_max_pct, 70) %, LQ_COOL_S (30) s passed since the last grant (a new run has time to
# ramp up) and fewer than LQ_CAP (6) slots are used. The first slot is always granted.
# A q entry passes a waiting take by the ceiling shadow (pass_q); an entry without run.wait is dropped by the watcher
# after LQ_NOWAIT_S (120) s; a second call with a name held by a live process is refused at once (exit code 3).
# Orphans: a waiter whose parent died or became 1 (kept in line 3 of run.wait) is removed from the queue, by itself
# when polling (rejoin, exit code 130) and by the watcher (watch). A slot/lock holder is never removed as an orphan
# (its work is going on).
# The body is inside { ...; exit; }: bash parses it whole before executing.
{
SD=${LQ_SCRIPTS:-$(cd "$(dirname "$0")" && pwd)}   # plugin scripts folder (the watcher and memory cap take files from here)
D=${LQ_DIR:-}   # queue state folder: LQ_DIR or paths.state_dir of .claude/orchestra.json
if [ -z "$D" ]; then
  SDIR=$(bash "$SD/config.sh" get paths.state_dir) || { echo "lockq: .claude/orchestra.json cannot be parsed (check: bash <plugin>/scripts/config.sh check)" >&2; exit 2; }
  D="${CLAUDE_PROJECT_DIR:-$PWD}/$SDIR"
fi
CPU_ADMIT=${LQ_CPU_ADMIT:-$(bash "$SD/config.sh" get queue.slots.cpu_max_pct)}
RAM_ADMIT=${LQ_RAM_ADMIT:-$(bash "$SD/config.sh" get queue.slots.mem_max_pct)}
L=$D/run.lock; Q=$D/run.queue; S=$D/run.slots; M=$D/run.meta; MAX=${LQ_CAP:-6}; POLL=${LQ_POLL_S:-10}
. "$SD/lockq_plat.sh"   # platform layer: Windows (Git Bash + PowerShell 7), Linux, macOS
MG=$SD/memguard.ps1    # Windows only
MC=${LQ_MC:-$SD/memcap.py}
PYMC=${LQ_PYTHON:-}   # project interpreter for the memory cap (empty - no cap)
mkdir -p "$S" "$M"; touch "$Q"
# A number read from a state file: digits only, so bash never evaluates text from the file as arithmetic.
num() { local v; v=$(printf '%s' "$1" | tr -cd '0-9'); printf '%s' "${v:-0}"; }
slots() { local n; n=$(ls -1 "$S" 2>/dev/null | wc -l); echo $((n + 0)); }
# can one more slot be granted: load is measured at the moment of the request (only the first in the queue calls it)
admit_q() {
  local n now cpu ram last ld; n=$(slots); [ "$n" -eq 0 ] && return 0; [ "$n" -ge "$MAX" ] && return 1
  now=$(date +%s); last=$(num "$(cat "$D/admit.last" 2>/dev/null || echo 0)")
  [ $((now - last)) -lt "${LQ_COOL_S:-30}" ] && return 1
  if [ -n "$LQ_FAKE_LOAD" ]; then ld="$LQ_FAKE_LOAD"; else ld=$(lq_load); fi
  [ -n "$ld" ] || return 1
  echo "$(date +%s) $ld" > "$D/load"; read -r cpu ram _ <<< "$ld"
  [ "$cpu" -lt "$CPU_ADMIT" ] && [ "$ram" -lt "$RAM_ADMIT" ]
}
head1() { head -1 "$Q"; }
pop() { [ "$(head1)" = "$1" ] && { tail -n +2 "$Q" > "$Q.p"; mv -f "$Q.p" "$Q"; }; }
ev() { echo "$(date '+%F %T') $*  | queue: $(tr '
' ' ' < "$Q")" >> "$D/run.log"; }
# Put yourself back into the queue and run.wait: two waiters with one name share run.wait/<name>, and the first to
# take it erased it - the second waited without a marker and a killed one left a dead head.
# run.wait/<name>: line 1 - pid (the watcher reads it too), line 2 - "kind ceiling_s wait_start" (for passing a
# take), line 3 - the waiter's parent pid.
rejoin() {
  # the waiter became an orphan (parent died or became 1) - it removes itself and takes neither slot nor lock
  if orphan_pid $$ "$WAIT_PPID"; then
    unqueue "$1"; unwait "$1"; ev "orphan $1: parent died, wait dropped"
    echo "$(date '+%F %T') wait of $1 dropped: parent died (orphan)" >> "$D/alerts.log"
    echo "lockq: the requester died - wait dropped" >&2; exit 130
  fi
  grep -qx "$1" "$Q" || { echo "$1" >> "$Q"; ev "rejoin $1"; }
  [ -f "$D/run.wait/$1" ] || echo "$WAIT_INFO" > "$D/run.wait/$1"
}
unwait() { local p; read -r p _ 2>/dev/null < "$D/run.wait/$1"; [ "$p" = "$$" ] && rm -f "$D/run.wait/$1"; return 0; }  # only our own
unqueue() { grep -vx "$1" "$Q" > "$Q.u"; mv "$Q.u" "$Q"; }  # remove a name from anywhere in the queue
# Orphan: the process is gone, or its parent became 1 or differs from the one recorded at queueing (line 3 of run.wait).
orphan_pid() {  # $1 waiter pid, $2 recorded parent (empty in old entries - not an orphan)
  local cur; cur=$(lq_ppid "$1") || return 0
  # parent 1: reparented to init - unless it was 1 at queueing (a container: the caller is run by pid 1)
  [ -n "$cur" ] && [ "$cur" -le 1 ] 2>/dev/null && [ "$2" != "$cur" ] && return 0
  [ -n "$2" ] && [ "$2" != 0 ] && [ "$cur" != "$2" ] && return 0
  return 1
}
# The name is held by a live process: it waits in the queue or holds a slot / lock - a second call with the same
# name is refused at once. Dead entries are not busy: the watcher removes them.
busy_name() {
  local p c
  if [ -f "$D/run.wait/$1" ] && grep -qx "$1" "$Q"; then
    read -r p _ < "$D/run.wait/$1"; [ -n "$p" ] && lq_alive "$p" && { echo "waits in the queue (pid $p)"; return 0; }
  fi
  if [ "$(owner)" = "$1" ] || [ -f "$S/$1" ]; then
    local what="slot"; [ "$(owner)" = "$1" ] && what="lock"
    [ -f "$M/$1" ] || return 1
    c=$(cat "$M/$1.cpid" 2>/dev/null)
    if [ -n "$c" ]; then lq_alive "$c" && { echo "holds the $what (run, pid $c)"; return 0; }; return 1; fi
    read -r _ _ _ legacy _ < "$M/$1"; [ "$legacy" = 1 ] && { echo "holds the $what (take/qtake without run, release with: release/qrelease $1)"; return 0; }
  fi
  return 1
}
# Passing a take by the ceiling shadow: a take at the head can wait a long time for a long slot while many entries
# stand behind it. A q entry $1 with ceiling $2 s takes a slot past the waiting take at the head if the take has
# waited longer than LQ_PASS_S (120) s, slots are busy and the entry's ceiling ends no later than the latest ceiling
# end among the current slots - the take waits no longer than it would without passing (the watcher kills by
# ceiling). The first q entry in order that fits does the passing.
SHADOW=0
pass_q() {
  local h hk ht0 now f n st mx e ep ek em; SHADOW=0
  h=$(head1); [ -n "$h" ] && [ "$h" != "$1" ] || return 1
  [ -f "$D/run.wait/$h" ] || return 1
  read -r hk _ ht0 <<< "$(sed -n 2p "$D/run.wait/$h" 2>/dev/null)"; ht0=$(num "$ht0")
  [ "$hk" = take ] || return 1
  now=$(date +%s); [ $((now - ${ht0:-$now})) -ge "${LQ_PASS_S:-120}" ] || return 1
  [ "$(slots)" -gt 0 ] || return 1  # no slots - the take's turn
  for f in "$S"/*; do
    n=$(basename "$f"); read -r _ st mx _ 2>/dev/null < "$M/$n" || return 1  # a slot without a ceiling - unknown
    st=$(num "$st"); mx=$(num "$mx")
    [ $((st + mx)) -gt "$SHADOW" ] && SHADOW=$((st + mx))
  done
  [ $((now + $2)) -le "$SHADOW" ] || return 1
  for e in $(sed -n '2,$p' "$Q"); do
    [ "$e" = "$1" ] && return 0
    [ -f "$D/run.wait/$e" ] || continue
    { read -r ep _; read -r ek em _; } < "$D/run.wait/$e"; em=$(num "$em")
    [ "$ek" = q ] && [ $((now + em)) -le "$SHADOW" ] && lq_alive "$ep" && return 1  # another one in front fits
  done
  return 1
}
owner() { cut -d' ' -f1 "$L/owner" 2>/dev/null; }
winpid() { lq_winpid "$1"; }
# meta: pid start max legacy cpu0 t0
meta_new() { echo "$2 $(date +%s) $3 $4 -1 0" > "$M/$1"; }
# STALL_S: --progress - no change of the output for this long is a hang. Read from the config only when a --progress
# holder is checked: a config.sh call costs a Python start, and every lockq call would pay it.
load_stall() {
  [ -n "$STALL_S" ] && return 0
  local m; m=$(bash "$SD/config.sh" get queue.stall_min 2>/dev/null)
  case "$m" in ''|*[!0-9]*) m=20;; esac
  STALL_S=${LQ_STALL_S:-$((m * 60))}
}
# Signature of the --progress path: a listing with sizes and mtimes (a file or a folder); "none" while it is absent.
progress_sig() {
  [ -e "$1" ] || { echo none; return; }
  { ls -lR --time-style=+%s "$1" 2>/dev/null || ls -lR "$1" 2>/dev/null; } | cksum | cut -d' ' -f1
}
free_holder() {  # $1 name, $2 reason
  if [ "$(owner)" = "$1" ]; then rm -f "$L/owner"; rmdir "$L" 2>/dev/null; pop "$1"; fi
  rm -f "$S/$1" "$M/$1" "$M/$1.port" "$M/$1.cpid" "$M/$1.jobcpu" "$M/$1.progress" "$M/$1.prog"
  ev "WATCHDOG free $1: $2"; echo "$(date '+%F %T') WATCHDOG $1: $2" >> "$D/alerts.log"
}
cyg_desc() {  # $1 MSYS pid: winpids of all descendants, comma-separated (fork+exec of Git Bash detaches the parent in Windows)
  local p a w
  for p in /proc/[0-9]*; do read -r a 2>/dev/null < "$p/ppid" || continue; read -r w 2>/dev/null < "$p/winpid"; echo "${p#/proc/} $a $w"; done |
    awk -v r="$1" '{par[$1] = $2; w[$1] = $3} END {q[r] = 1; ch = 1
      while (ch) { ch = 0; for (k in par) if (!(k in q) && (par[k] in q)) { q[k] = 1; ch = 1 } }
      s = ""; for (k in q) if (k != r && w[k] != "") s = s (s == "" ? "" : ",") w[k]; print s}'
}
watch() {
  local now; now=$(date +%s)
  # watch.last is read while another process writes it: an empty string in $((now - )) is a parse error and the
  # waiting process exited. Read with a check, write through mv.
  local last; last=$(cat "$D/watch.last" 2>/dev/null); [[ $last =~ ^[0-9]+$ ]] || last=0
  [ $((now - last)) -lt ${LQ_WATCH_S:-60} ] && return 0
  mkdir "$D/watch.mx" 2>/dev/null || { [ $((now - $(lq_mtime "$D/watch.mx" || echo $now))) -gt 180 ] && rmdir "$D/watch.mx"; return 0; }
  echo "$now" > "$D/watch.last.$$" && mv -f "$D/watch.last.$$" "$D/watch.last"
  local holders n
  holders="$(owner) $(ls -1 "$S" 2>/dev/null | tr '\n' ' ')"
  for n in $holders; do
    [ -f "$M/$n" ] || continue
    read -r pid start max legacy cpu0 t0 < "$M/$n"; start=$(num "$start"); max=$(num "$max"); t0=$(num "$t0")
    local st alive cpu cnt ext="" w
    [ "$LQ_OS" = win ] && [ -f "$M/$n.cpid" ] && [ -d "/proc/$(cat "$M/$n.cpid")" ] && ext=$(cyg_desc "$(cat "$M/$n.cpid")")
    st=$(lq_tree_info "$pid" "$ext"); read -r alive cpu cnt <<< "$st"
    # Under memcap the descendants of a nested `bash script` drop out of the tree (fork+exec detaches the parent in
    # Windows, and the MSYS table under the native memcap starts anew) - the watcher released a live job as "+0.0 s".
    # memcap writes run.meta/<name>.jobcpu every 15 s: the CPU of the whole job object (finished processes included,
    # never decreases) and the pids of its processes. A fresh one (up to 90 s) replaces the tree sum, and the pids go
    # into the kill list.
    local jc="" jp=""
    if [ -n "$alive" ] && [ -f "$M/$n.jobcpu" ] && [ $((now - $(lq_mtime "$M/$n.jobcpu" || echo 0))) -le 90 ]; then
      read -r jc jp < "$M/$n.jobcpu" 2>/dev/null
      if [[ $jc =~ ^[0-9]+(\.[0-9]+)?$ ]]; then cpu=$jc; [ -n "$jp" ] && ext="${ext:+$ext,}$jp"; fi
    fi
    if [ -n "$alive" ] && [ -f "$M/$n.port" ]; then  # a server outside the tree that the command waits for
      local sp sst sa sc; sp=$(lq_listen_pid "$(cat "$M/$n.port")")
      if [ -n "$sp" ]; then sst=$(lq_tree_info "$sp"); read -r sa sc _ <<< "$sst"
        [ "$sa" = 1 ] && cpu=$(awk -v a="$cpu" -v b="$sc" 'BEGIN{printf "%.1f", a+b}'); fi
    fi
    [ -z "$alive" ] && continue
    if [ $((now - start)) -gt "$max" ]; then
      [ "$alive" = 1 ] && lq_kill_tree $pid ${ext//,/ }
      free_holder "$n" "held $(( (now - start) / 60 )) min, ceiling $((max / 60)) min, tree $pid killed"; continue
    fi
    if [ "$alive" = 0 ]; then
      # the holder may have released the lock itself during the check: release only if meta still exists
      [ "$legacy" = 0 ] && [ -f "$M/$n" ] && free_holder "$n" "holder process $pid finished without releasing the lock"
      continue
    fi
    [ "$legacy" = 1 ] && continue  # bare take/qtake: the root is the call shell, work goes in separate commands
    # --progress: the output (run.meta/<name>.prog: "signature last_change") has not changed for STALL_S - a hang
    if [ "$alive" = 1 ] && [ -f "$M/$n.progress" ]; then
      local pg psig psince psg
      load_stall
      pg=$(cat "$M/$n.progress"); psg=$(progress_sig "$pg")
      read -r psig psince < "$M/$n.prog" 2>/dev/null
      if [ "$psg" != "$psig" ] || [ -z "$psince" ]; then psince=$now; echo "$psg $now" > "$M/$n.prog"; fi
      if [ $((now - psince)) -ge "$STALL_S" ]; then
        lq_kill_tree $pid ${ext//,/ }
        free_holder "$n" "no output progress $(( (now - psince) / 60 )) min ($pg), tree $pid killed"; continue
      fi
    fi
    if [ "$cpu0" = -1 ] || [ "$t0" = 0 ]; then echo "$pid $start $max $legacy $cpu $now" > "$M/$n"; continue; fi
    # Task 935: any CPU change of 3 s or more (either way) from the remembered point is visible work: the point
    # moves to now at every check. Only a holder with no such change for LQ_HANG_S in a row is killed below.
    # The minute-by-minute check can land in a pause between runs (cpu = 0.0), so one point is not enough.
    if awk -v a="$cpu" -v b="$cpu0" 'BEGIN{d=a-b; exit !(d>=3 || d<=-3)}'; then
      echo "$pid $start $max $legacy $cpu $now" > "$M/$n"; continue
    fi
    if [ $((now - t0)) -ge ${LQ_HANG_S:-600} ]; then
      # the tree's CPU sum drops when children exit - that is work, not a hang: only a non-decreasing sum with
      # growth < 3 s hangs
      if awk -v a="$cpu" -v b="$cpu0" 'BEGIN{exit !(a-b<3 && a-b>=0)}'; then
        lq_kill_tree $pid ${ext//,/ }
        free_holder "$n" "hung: CPU of tree $pid over $(( (now - t0) / 60 )) min +$(awk -v a="$cpu" -v b="$cpu0" 'BEGIN{printf "%.1f", a-b}') s, tree killed"
      else echo "$pid $start $max $legacy $cpu $now" > "$M/$n"; fi
    fi
  done
  # queue entries whose waiting process died (killed without trap): otherwise a dead head holds everyone
  local q w qp nw seen
  mkdir -p "$D/run.nowait"
  for q in $(cat "$Q" 2>/dev/null); do
    w="$D/run.wait/$q"; nw="$D/run.nowait/$q"
    if [ ! -f "$w" ]; then
      # An entry without run.wait: the waiter was killed and a same-name twin erased the marker, or join put the
      # name. A holder (take at the head until release, a slot) is not it. Dropped LQ_NOWAIT_S (120) s after the
      # watcher first saw it: acquire writes the name into the queue slightly before the marker.
      if [ "$(owner)" = "$q" ] || [ -f "$S/$q" ]; then rm -f "$nw"; continue; fi
      [ -f "$nw" ] || { echo "$now" > "$nw"; continue; }
      seen=$(num "$(cat "$nw" 2>/dev/null || echo "$now")")
      [ $((now - seen)) -lt "${LQ_NOWAIT_S:-120}" ] && continue
      rm -f "$nw"; unqueue "$q"
      ev "WATCHDOG drop $q: entry without run.wait for $(( (now - seen) / 60 )) min"
      echo "$(date '+%F %T') WATCHDOG $q: queue entry without run.wait (no waiter) $((now - seen)) s, dropped" >> "$D/alerts.log"
      continue
    fi
    rm -f "$nw"; read -r qp _ < "$w"
    # the waiter became an orphan (parent died or became 1) - dropped like a dead one
    orphan_pid "$qp" "$(sed -n 3p "$w" 2>/dev/null)" || continue
    rm -f "$w"; unqueue "$q"
    ev "WATCHDOG drop $q: waiting process $qp died or became an orphan"; echo "$(date '+%F %T') WATCHDOG $q: waiting process $qp died or became an orphan, entry dropped from the queue" >> "$D/alerts.log"
  done
  for nw in "$D"/run.nowait/*; do [ -f "$nw" ] && ! grep -qx "$(basename "$nw")" "$Q" && rm -f "$nw"; done
  # queue stall: entries wait, and nobody got the lock or a slot for LQ_QSTALL_S. Alert only - nothing is killed.
  # waiters: queue entries that hold neither the lock nor a slot (a take holder stays in the queue until release)
  local qn gl qa hn hst hmax hmin g e ow
  qn=0; ow=$(owner)
  for e in $(cat "$Q" 2>/dev/null); do [ "$e" = "$ow" ] || [ -f "$S/$e" ] || qn=$((qn + 1)); done
  if [ "$qn" -gt 0 ]; then
    gl=$(num "$(cat "$D/grant.last" 2>/dev/null || echo 0)")
    [ "$gl" -eq 0 ] && { gl=$now; echo "$now" > "$D/grant.last"; }
    if [ $((now - gl)) -ge "${LQ_QSTALL_S:-1800}" ]; then
      qa=$(num "$(cat "$D/qstall.alert" 2>/dev/null || echo 0)")
      if [ $((now - qa)) -ge "${LQ_QSTALL_EVERY_S:-1800}" ]; then
        echo "$now" > "$D/qstall.alert"
        hn=$(owner); [ -n "$hn" ] || hn=$(ls -1 "$S" 2>/dev/null | head -1)
        if [ -n "$hn" ] && [ -f "$M/$hn" ]; then
          read -r _ hst hmax _ < "$M/$hn"; hmin=$(( (now - $(num "$hst")) / 60 ))
          hn="$hn $hmin min (ceiling $(( $(num "$hmax") / 60 )) min)"
        else hn="nobody"; fi
        g=unknown
        if [ -n "$hn" ] && [ "$hn" != nobody ] && [ -f "$M/${hn%% *}.progress" ]; then
          read -r _ psince < "$M/${hn%% *}.prog" 2>/dev/null
          if [ $((now - $(num "$psince"))) -lt 600 ]; then g=growing; else g="not growing"; fi
        fi
        echo "$(date '+%F %T') QUEUE STALL: $qn waiting, holder $hn, output $g" >> "$D/alerts.log"
        ev "QUEUE STALL: $qn waiting, holder $hn, output $g"
      fi
    fi
  fi
  rmdir "$D/watch.mx" 2>/dev/null; return 0
}
acquire() {  # $1 take|q $2 name $3 what $4 pid $5 max_sec $6 legacy
  local why; mkdir -p "$D/run.wait"
  if why=$(busy_name "$2"); then  # a second process with the same name - refused at once
    ev "refuse $1 $2: name busy, $why"; echo "name busy: $2 $why - choose another name" >&2; exit 3
  fi
  WAIT_PPID=$PPID   # the waiter's parent; if it changed or became 1 - an orphan, dropped
  WAIT_INFO="$$
$1 $5 $(date +%s)
$WAIT_PPID"
  grep -qx "$2" "$Q" || echo "$2" >> "$Q"
  echo "$WAIT_INFO" > "$D/run.wait/$2"
  if [ "$1" = take ]; then
    ev "take-wait $2 $3"
    while true; do
      until rejoin "$2"; watch; [ "$(head1)" = "$2" ] && [ "$(slots)" -eq 0 ] && mkdir "$L" 2>/dev/null; do sleep "$POLL"; done
      [ "$(slots)" -eq 0 ] && break  # a slot taken by passing in the same second: yield and keep waiting
      rmdir "$L" 2>/dev/null; sleep "$POLL"
    done
    unwait "$2"; echo "$2 $(date '+%F %T') $3" > "$L/owner"; meta_new "$2" "$4" "$5" "$6"; date +%s > "$D/grant.last"; ev "take $2"; echo "lock taken $(date +%T)"
  else
    ev "qtake-wait $2 $3"
    local by=""
    while true; do
      # a second slot under the same name waits; not the head - only by passing a take (pass_q)
      until rejoin "$2"; watch; { [ "$(head1)" = "$2" ] && by="" || { pass_q "$2" "$5" && by=$(head1); }; } \
        && [ ! -d "$L" ] && [ ! -f "$S/$2" ] && admit_q; do sleep "$POLL"; done
      echo "$(date '+%F %T') $3" > "$S/$2"
      [ -d "$L" ] || break  # a take took the lock in the same second - yield
      rm -f "$S/$2"; sleep "$POLL"
    done
    unwait "$2"; date +%s > "$D/admit.last"; date +%s > "$D/grant.last"; meta_new "$2" "$4" "$5" "$6"
    if [ -n "$by" ]; then unqueue "$2"; ev "qtake $2 past take $by (shadow until $(lq_clock "$SHADOW"), slots $(slots), load $(cut -d' ' -f2,3 "$D/load" 2>/dev/null))"
    else pop "$2"; ev "qtake $2 (slots $(slots), load $(cut -d' ' -f2,3 "$D/load" 2>/dev/null))"; fi
    echo "slot taken $(date +%T) ($(slots)/$MAX)"
  fi
}
LEG=$(( ${LQ_MAX_MIN:-40} * 60 ))
case "$1" in
  join) grep -qx "$2" "$Q" || echo "$2" >> "$Q"; cat "$Q";;
  take) acquire take "$2" "$3" "$(winpid $PPID)" "$LEG" 1;;
  qtake) acquire q "$2" "$3" "$(winpid $PPID)" "$LEG" 1;;
  release)
    if [ "$(owner)" = "$2" ]; then rm -f "$L/owner"; rmdir "$L" 2>/dev/null; rm -f "$M/$2" "$M/$2.port" "$M/$2.cpid" "$M/$2.jobcpu" "$M/$2.progress" "$M/$2.prog"; ev "release $2"; echo "lock released $(date +%T)"
    else ev "release $2 (the lock is not his: $(owner))"; echo "lock not held by $2"; fi
    pop "$2"; cat "$Q";;
  qrelease) rm -f "$S/$2" "$M/$2" "$M/$2.port" "$M/$2.cpid" "$M/$2.jobcpu" "$M/$2.progress" "$M/$2.prog"; ev "qrelease $2"; echo "slot released $(date +%T) ($(slots)/$MAX)";;
  run)
    n=$2; kind=$3; mins=$4; what=$5; shift 5; port=; prog=
    while [ "$1" = "--port" ] || [ "$1" = "--progress" ]; do
      if [ "$1" = "--port" ]; then port=$2; else prog=$2; fi; shift 2
    done; [ "$1" = "--" ] && shift
    case "$port" in ''|*[!0-9]*) port=;; esac
    case "$prog" in /*|[A-Za-z]:*) ;; ?*) prog="$PWD/$prog";; *) prog=;; esac
    [ "$kind" = take ] || [ "$kind" = q ] || { echo "run: kind is take or q"; exit 2; }
    # Builds and tests go to the remote build machine (scripts/vm.sh) when one is configured
    # (machines.remote.enabled, or a compute.json in the state dir); the local machine stays for heavy runs that
    # cannot move. Locally only with the prefix "home:" in the task description (the former Russian prefix still works).
    HOME_PFX=$'\xd0\xb4\xd0\xbe\xd0\xbc:'
    REMOTE_ON=
    [ -f "$D/compute.json" ] && REMOTE_ON=1
    [ "$(bash "$SD/config.sh" get machines.remote.enabled 2>/dev/null)" = true ] && REMOTE_ON=1
    # commands that go to the remote build machine: an extended regex, config key machines.remote.commands (empty - none)
    REMOTE_CMDS=
    [ -n "$REMOTE_ON" ] && REMOTE_CMDS=$(bash "$SD/config.sh" get machines.remote.commands 2>/dev/null)
    if [ -n "$REMOTE_ON" ] && [ -n "$REMOTE_CMDS" ] && printf '%s %s' "$what" "$*" | grep -Eq "(^|[^[:alnum:]_])($REMOTE_CMDS)" \
       && [ "${what#home:}" = "$what" ] && [ "${what#"$HOME_PFX"}" = "$what" ]; then
      # compute.json: {"build_host": "remote", "remote": "off"}; the key is "remote"
      if grep -Eq '"(remote|tjs)": *"off"' "$D/compute.json" 2>/dev/null; then
        echo "run: builds and tests (machines.remote.commands) go to the remote build machine, not the local one (the remote machine is switched off in compute.json)." >&2
        echo "run: run them with: VM_WS=<branch> as in the project instructions (machines and commands - in .claude/orchestra.json). Locally only with the prefix home: in the description." >&2
      else
        echo "run: builds and tests (machines.remote.commands) go to the remote build machine, not the local one." >&2
        echo "run: run them as in the project instructions (machines and commands - in .claude/orchestra.json). Locally only with the prefix home: in the description." >&2
      fi
      exit 3
    fi
    [ -n "${LQ_CHECK_ONLY:-}" ] && exit 0
    case "$mins" in ''|*[!0-9]*) echo "run: minutes must be an integer"; exit 2;; esac
    acquire "$kind" "$n" "$what" "$(winpid $$)" $((mins * 60)) 0
    [ -n "$port" ] && echo "$port" > "$M/$n.port"; echo $$ > "$M/$n.cpid"
    [ -n "$prog" ] && echo "$prog" > "$M/$n.progress"
    [ "$LQ_OS" = win ] && { export LQ_JOBCPU; LQ_JOBCPU=$(cygpath -w "$M/$n.jobcpu"); }  # CPU of the memcap job object - for the watcher
    # a slot runs at lowered priority: the user's windows are not slowed (children inherit the class)
    [ "$kind" = q ] && lq_lower_prio
    if [ "$kind" = take ]; then trap 'bash "$0" release "$n" >/dev/null' EXIT; else trap 'bash "$0" qrelease "$n" >/dev/null' EXIT; fi
    # Memory limit for the whole command tree (scripts/memcap.py, Windows Job Object; Windows only): LQ_MEM_GB, default
    # 16 GB, 0 - no limit.
    # Exceeding it fails this computation instead of freezing the machine (the memory guard is the last resort).
    # MinGW (dlltool.exe for raw-dylib: pyo3, getrandom, windows-sys, parking_lot_core) goes into the PATH of the
    # child command only.
    WL=$HOME/.winlibs/mingw64/bin; CPATH_=$PATH
    if [ -d "$WL" ] && ! printf ':%s:' "$PATH" | grep -q ":$WL:"; then CPATH_="$WL:$PATH"; fi
    if [ "$LQ_OS" = win ] && [ "${LQ_MEM_GB:-16}" != 0 ] && [ -n "$PYMC" ] && [ -f "$MC" ]; then PATH="$CPATH_" "$PYMC" "$(cygpath -w "$MC")" "${LQ_MEM_GB:-16}" -- "$@"; else PATH="$CPATH_" "$@"; fi
    rc=$?; exit $rc;;
  watchd)
    # Permanent watcher (a Scheduled Task named in LQ_WATCHDOG_TASK at Windows logon, cron/systemd on Linux, launchd on macOS): one instance,
    # a heartbeat in watchd.alive every 30 s. A second instance exits at once; an instance with a dead PID is replaced.
    me=$(winpid $$)
    if ! mkdir "$D/watchd.lock" 2>/dev/null; then
      old=$(cat "$D/watchd.lock/pid" 2>/dev/null)
      st=$(lq_tree_info "${old:-0}")
      # a live pid is not enough: after a reboot the number can belong to another process; the heartbeat decides
      hb=$(num "$(cat "$D/watchd.alive" 2>/dev/null || echo 0)"); hage=$(( $(date +%s) - hb ))
      [ "${st%% *}" = 1 ] && [ "$hage" -lt 120 ] && { echo "watchd is already running (pid $old)"; exit 0; }
      ev "watchd: the previous instance $old is not alive or has no heartbeat for $hage s, replacing"
    fi
    echo "$me" > "$D/watchd.lock/pid"; ev "watchd start $me"
    trap 'rm -f "$D/watchd.lock/pid"; rmdir "$D/watchd.lock" 2>/dev/null; ev "watchd stop $me"' EXIT
    # pythonw - no console window (a python.exe window flashed once a minute)
    # the same lookup as config.sh: a candidate counts only if it really runs (a Store stub named python3 exits 49)
    if [ -z "${LQ_PYTHONW:-}" ] && [ -z "$PYMC" ]; then
      PYW=""; for cand in py python3 python; do "$cand" -c 'import sys' >/dev/null 2>&1 && { PYW=$cand; break; }; done
      [ -n "$PYW" ] || { echo "lockq: no Python found" >&2; exit 2; }
    else PYW=${LQ_PYTHONW:-$PYMC}; fi
    LW=${LQ_LIMITWAKE:-$SD/limitwake.py}
    SW=${LQ_STALLWAKE:-$SD/stallwake.py}
    # memory guard (scripts/memguard.ps1): only when page.port > 0 (the project has a page server to protect)
    PGPORT=$(bash "$SD/config.sh" get page.port 2>/dev/null); case "$PGPORT" in ''|*[!0-9]*) PGPORT=0;; esac
    i=0
    while true; do
      date +%s > "$D/watchd.alive"; watch
      # memory guard: every 2 min start it if not alive; a live one exits at once
      [ $((i % 4)) = 0 ] && [ -z "$LQ_NO_MEMGUARD" ] && [ "$PGPORT" -gt 0 ] && [ "$LQ_OS" = win ] && { pwsh -NoProfile -WindowStyle Hidden -File "$(cygpath -w "$MG")" -StateDir "$(cygpath -w "$D")" -Port "$PGPORT" >/dev/null 2>&1 & }
      # wake-up after an account usage limit - once a minute (scripts/limitwake.py), at most 6 min
      [ $((i % 2)) = 0 ] && [ -z "$LQ_NO_LIMITWAKE" ] && lq_timeout 360 "$PYW" "$LW" >/dev/null 2>&1
      # stall watch over the orchestrator agents - once a minute (scripts/stallwake.py, off by default)
      [ -z "$LQ_NO_STALLWAKE" ] && lq_timeout 360 "$PYW" "$SW" >/dev/null 2>&1
      i=$((i + 1)); sleep 30
    done;;
  status)
    echo "run.lock: $(cat "$L/owner" 2>/dev/null || echo free)"; echo "slots ($(slots)/$MAX):"
    for f in "$S"/*; do [ -f "$f" ] && echo "  $(basename "$f") $(cat "$f") (minutes: $(( ($(date +%s) - $(lq_mtime "$f")) / 60 )))"; done
    echo "queue:"; cat "$Q"
    read -r lt lc lr lf 2>/dev/null < "$D/load" && echo "load at the last slot request: CPU $lc%, memory $lr% (free $lf GB), $(( $(date +%s) - $(num "$lt") )) s ago; a new slot at CPU < $CPU_ADMIT% and memory < $RAM_ADMIT% (the values in use)"
    a=$(num "$(cat "$D/watchd.alive" 2>/dev/null || echo 0)"); age=$(( $(date +%s) - a ))
    if [ "$age" -lt 120 ]; then echo "watcher: alive (pid $(cat "$D/watchd.lock/pid" 2>/dev/null), heartbeat $age s ago)"; else
      if [ "$LQ_OS" = win ] && [ -n "$LQ_WATCHDOG_TASK" ]; then echo "watcher: NOT RUNNING (heartbeat $age s ago) - Start-ScheduledTask \"$LQ_WATCHDOG_TASK\""
      elif [ "$LQ_OS" = win ]; then echo "watcher: NOT RUNNING (heartbeat $age s ago) - no watchdog_task set: set it in .claude/orchestra.json (queue.watchdog_task) and start that Scheduled Task"
      else echo "watcher: NOT RUNNING (heartbeat $age s ago) - start: bash $SD/lockq.sh watchd (cron, systemd or launchd)"; fi
    fi
    [ -f "$D/alerts.log" ] && { echo "watcher (latest):"; tail -3 "$D/alerts.log"; };;
esac
exit
}
