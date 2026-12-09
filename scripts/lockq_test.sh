#!/bin/bash
# Test rig for the lockq.sh queue: every case runs in its own temporary LQ_DIR, the load is faked, timers are short.
# It does not touch the working queue.
#   bash scripts/lockq_test.sh [path to lockq.sh]   - by default scripts/lockq.sh next to this file
# LQ_OLD=<previous lockq.sh> - one more case: a mix of versions (the previous watchd and new waiters).
# LQ_PYTHON=<python interpreter> - needed only for the nested-job CPU case (case 6, skipped without it).
# Exit code 0 - all cases passed.
# The body is inside { ...; exit; }: editing the file does not break a running pass.
{
LQ=${1:-$(dirname "$0")/lockq.sh}
ROOT=$(mktemp -d "${TMPDIR:-/tmp}/lockq_test.XXXXXX")
export LQ_FAKE_LOAD="10 20 30" LQ_COOL_S=0 LQ_WATCH_S=1 LQ_POLL_S=1 LQ_PASS_S=3 LQ_NOWAIT_S=4 LQ_NO_LIMITWAKE=1
fails=0
ok() { echo "  ok: $*"; }
bad() { echo "  FAIL: $*"; fails=$((fails + 1)); }
new_dir() { export LQ_DIR="$ROOT/$1"; mkdir -p "$LQ_DIR"; echo "== $1"; }
log() { cat "$LQ_DIR/run.log" 2>/dev/null; }
line_of() { log | grep -n -- "$1" | head -1 | cut -d: -f1; }  # number of the first run.log line with the text
q() { bash "$LQ" "$@"; }

# 1. Plain take / q / run: the command's exit code, lock and slots released, queue empty.
new_dir normal
echo '{}' > "$LQ_DIR/compute.json"   # a remote build machine is configured: pytest locally needs the prefix home:
q run A take 1 "a" -- sh -c 'exit 7' >/dev/null; rc=$?
[ "$rc" = 7 ] && ok "run take: command code 7" || bad "run take: code $rc"
q run G q 1 "g" -- python -m pytest -q >/dev/null 2>&1; rc=$?
[ "$rc" = 3 ] && ok "run: pytest without home: refused (code 3)" || bad "run: pytest without home: code $rc"
q run B q 1 "b" -- true >/dev/null; rc=$?
[ "$rc" = 0 ] && ok "run q: code 0" || bad "run q: code $rc"
q run C1 q 1 "c1" -- sleep 4 >/dev/null & q run C2 q 1 "c2" -- sleep 4 >/dev/null & wait
log | grep -q "qtake C1 (slots" && log | grep -q "qtake C2 (slots" && ok "two slots in a row" || bad "two slots"
[ "$(line_of 'qtake C2')" -lt "$(line_of 'qrelease C1')" ] || [ "$(line_of 'qtake C1')" -lt "$(line_of 'qrelease C2')" ] \
  && ok "slots at the same time" || bad "slots not at the same time"
for e in "take A" "release A" "qtake B" "qrelease B"; do log | grep -q "$e" || bad "no event \"$e\""; done
[ ! -s "$LQ_DIR/run.queue" ] && [ ! -d "$LQ_DIR/run.lock" ] && [ -z "$(ls "$LQ_DIR/run.slots")" ] \
  && ok "queue, lock and slots are empty" || bad "left over: queue \"$(cat "$LQ_DIR/run.queue")\", slots $(ls "$LQ_DIR/run.slots")"
q run L take 1 "l" -- sleep 4 >/dev/null & sleep 1.5
q run P q 1 "p" -- true >/dev/null
[ "$(line_of 'qtake P')" -gt "$(line_of 'release L  |')" ] && ok "q waits while the lock is held" || bad "q took a slot under the lock"
wait

# 2a. An entry without run.wait at the head (the waiter was killed, a twin erased the marker): the watcher drops it
# after LQ_NOWAIT_S.
new_dir nowait
echo Z > "$LQ_DIR/run.queue"
t0=$(date +%s); timeout 60 bash "$LQ" run T2 take 1 "t2" -- true >/dev/null; rc=$?; dt=$(( $(date +%s) - t0 ))
[ "$rc" = 0 ] && grep -q "WATCHDOG Z: queue entry without run.wait" "$LQ_DIR/alerts.log" 2>/dev/null \
  && ok "dead head Z dropped in $dt s, take went through" || bad "Z not dropped (code $rc, $dt s)"
log | grep -q "WATCHDOG drop Z" || bad "no drop Z event in run.log"

# 2b. A take holder stands in the queue without run.wait until release - it must not be dropped.
new_dir holder
q run H take 1 "h" -- sleep 9 >/dev/null & sleep 1.5
q run P2 q 1 "p2" -- true >/dev/null; wait
log | grep -q "drop H" && bad "holder H dropped as a dead entry" || ok "holder H not dropped"

# 2c. The waiter is killed with kill -9 (no trap): dropped as before (the waiting process died).
new_dir deadwaiter
q run H3 take 1 "h3" -- sleep 6 >/dev/null & sleep 1.5
bash "$LQ" run X q 1 "x" -- true >/dev/null & xp=$!; sleep 1.5
kill -9 "$xp" 2>/dev/null; wait "$xp" 2>/dev/null
q run Y q 1 "y" -- true >/dev/null; wait  # the check is called by a waiter; in production also by watchd
grep -q "WATCHDOG X: waiting process" "$LQ_DIR/alerts.log" 2>/dev/null && ok "killed waiter X dropped" || bad "X not dropped"

# 2d. The only queue entry is dead (grep -v without output used to prevent mv): watchd drops it.
new_dir onlydead
echo Y > "$LQ_DIR/run.queue"; mkdir -p "$LQ_DIR/run.wait"; printf "999999
q 60 0
" > "$LQ_DIR/run.wait/Y"
timeout 6 bash "$LQ" watchd >/dev/null 2>&1
[ ! -s "$LQ_DIR/run.queue" ] && ok "the only dead entry dropped" || bad "left over: $(cat "$LQ_DIR/run.queue")"

# 3. Passing a take by the ceiling shadow: a long slot LONG (ceiling 10 min), take T at the head waits; TOOLONG
# (20 min) does not fit and waits after T; SHORT (1 min) fits and passes without waiting for the end of LONG; T goes
# before TOOLONG.
new_dir backfill
q run LONG q 10 "long" -- sleep 25 >/dev/null & sleep 1.5
q run T take 5 "t" -- sleep 2 >/dev/null & sleep 1
q run TOOLONG q 20 "toolong" -- sleep 1 >/dev/null & sleep 1
q run SHORT q 1 "short" -- sleep 3 >/dev/null & wait
s=$(line_of "qtake SHORT past take T"); r=$(line_of "qrelease LONG"); tk=$(line_of "take T  |")
tl=$(line_of "qtake TOOLONG"); rt=$(line_of "release T  |")
[ -n "$s" ] && [ "$s" -lt "$r" ] && ok "SHORT passed the take before the end of LONG" || bad "SHORT did not pass (lines $s / $r)"
[ -n "$tk" ] && [ "$tk" -gt "$r" ] && ok "take T after the end of LONG and SHORT" || bad "take T not on time ($tk)"
[ -n "$tl" ] && [ "$tl" -gt "$rt" ] && ok "TOOLONG did not fit the shadow - after T" || bad "TOOLONG passed ($tl / $rt)"
log | grep -q "past take T" && ! log | grep -q "qtake TOOLONG past" || bad "TOOLONG passed"

# 3b. A take waits less than LQ_PASS_S - no passing (a short wait keeps the previous order).
new_dir nopass
export LQ_PASS_S=60
q run LONG2 q 10 "long2" -- sleep 6 >/dev/null & sleep 1.5
q run T3 take 5 "t3" -- true >/dev/null & sleep 1
q run SHORT2 q 1 "short2" -- true >/dev/null & wait
export LQ_PASS_S=3
[ "$(line_of 'qtake SHORT2')" -gt "$(line_of 'release T3  |')" ] && ok "no passing before LQ_PASS_S: SHORT2 after T3" || bad "SHORT2 passed too early"

# 4. A second call with a busy name is refused at once (code 3, "name busy"): holds a slot; waits in the queue.
new_dir dup
q run DUP q 1 "dup" -- sleep 5 >/dev/null & until [ -f "$LQ_DIR/run.meta/DUP.cpid" ]; do sleep 0.2; done  # the slot is really held
out=$(q run DUP q 1 "dup2" -- true 2>&1); rc=$?
[ "$rc" = 3 ] && echo "$out" | grep -q "name busy: DUP holds the slot" && ok "name holds a slot - refused: $out" || bad "holds a slot: code $rc \"$out\""
q run LK take 1 "lk" -- sleep 6 >/dev/null & sleep 1.5
q run W q 1 "w" -- true >/dev/null & sleep 1.5
out=$(q run W q 1 "w2" -- true 2>&1); rc=$?
[ "$rc" = 3 ] && echo "$out" | grep -q "name busy: W waits in the queue" && ok "name waits in the queue - refused" || bad "waits: code $rc \"$out\""
out=$(q take LK "lk2" 2>&1); rc=$?
[ "$rc" = 3 ] && echo "$out" | grep -q "name busy: LK" && ok "bare take with a busy name - refused: $out" || bad "take: code $rc \"$out\""
wait
q run DUP q 1 "dup3" -- true >/dev/null; rc=$?
[ "$rc" = 0 ] && ok "after release the name is free again" || bad "name after release: code $rc"

# 5. A mix of versions on replacement (LQ_OLD=<previous lockq.sh>): the previous watcher (watchd) does not drop a live
# waiter of the new version - the pid is in the first line of run.wait, as before.
if [ -n "$LQ_OLD" ]; then
  new_dir mixed
  q run LK2 take 1 "lk2" -- sleep 8 >/dev/null & sleep 1.5
  q run NW q 1 "nw" -- true >/dev/null & sleep 1.5
  timeout 4 bash "$LQ_OLD" watchd >/dev/null 2>&1; wait
  grep -q "WATCHDOG NW" "$LQ_DIR/alerts.log" 2>/dev/null && bad "the previous watcher dropped live NW" || ok "the previous watcher did not drop live NW"
  log | grep -q "qtake NW" && ok "NW got its slot" || bad "NW without a slot"
fi

# 6. Under memcap the descendants of a nested `bash script` drop out of the process tree - the watcher takes the CPU
# of the job object (run.meta/<name>.jobcpu). A busy nested python is not dropped; an idle one is dropped and killed.
PYV=${LQ_PYTHON:-}
if [ -n "$PYV" ] && [ -x "$PYV" ] && [ "${LQ_TEST_JOB:-1}" = 1 ]; then
  new_dir jobcpu
  J="$ROOT/jobcpu"
  printf 'import time\nt = time.time() + 20\nwhile time.time() < t:\n    pass\n' > "$J/burn.py"
  printf 'import os, sys, time\nopen(sys.argv[1], "w").write(str(os.getpid()))\ntime.sleep(25)\n' > "$J/idle.py"
  printf '#!/bin/bash\n"%s" "%s" $ARGS\n' "$PYV" "\$PYF" > "$J/inner.sh"
  printf '#!/bin/bash\nbash "%s"\n' "$J/inner.sh" > "$J/outer.sh"
  export LQ_MC=${LQ_MC:-$(dirname "$LQ")/memcap.py} LQ_JOBCPU_S=2 LQ_HANG_S=8
  PYF="$(cygpath -w "$J/burn.py")" ARGS="" q run BUSY q 1 "busy" -- bash "$J/outer.sh" >/dev/null & sleep 3
  q run WB take 1 "wb" -- true >/dev/null; wait
  log | grep -q "WATCHDOG free BUSY" && bad "busy nested python dropped: $(log | grep 'WATCHDOG free BUSY')" \
    || ok "busy nested python under memcap not dropped"
  PYF="$(cygpath -w "$J/idle.py")" ARGS="$(cygpath -w "$J/idle.pid")" q run IDLE q 1 "idle" -- bash "$J/outer.sh" >/dev/null & sleep 3
  q run WI take 1 "wi" -- true >/dev/null; wait
  log | grep -q "WATCHDOG free IDLE: hung" && ok "idle nested job dropped" || bad "idle one not dropped"
  p=$(cat "$J/idle.pid" 2>/dev/null)
  [ -n "$p" ] && ! tasklist //FI "PID eq $p" //NH | grep -q "$p" && ok "idle python $p killed" || bad "python $p alive"
  unset LQ_JOBCPU_S LQ_HANG_S
fi

# 7. An orphaned waiter (its parent killed with kill -9, the process itself alive) is dropped from the queue in <= 30 s.
new_dir orphanwaiter
export LQ_CAP=1
q run H4 q 1 "h4" -- sleep 12 >/dev/null & sleep 1.5
bash -c "bash '$LQ' run OW q 1 'ow' -- true; echo done > '$ROOT/ow.out'" >/dev/null 2>&1 & wp=$!
sleep 2; grep -qx OW "$LQ_DIR/run.queue" || bad "OW did not enter the queue"
kill -9 "$wp" 2>/dev/null; wait "$wp" 2>/dev/null
t0=$(date +%s); while grep -qx OW "$LQ_DIR/run.queue" && [ $(( $(date +%s) - t0 )) -lt 30 ]; do sleep 1; done
dt=$(( $(date +%s) - t0 ))
if ! grep -qx OW "$LQ_DIR/run.queue" && log | grep -qE "(orphan|drop) OW"; then ok "orphaned waiter OW dropped in $dt s"; else bad "OW stayed in the queue ($dt s)"; fi
unset LQ_CAP; wait
[ -f "$ROOT/ow.out" ] && bad "orphaned OW still ran its command" || ok "the orphan's command did not run"

# 8. --progress: a busy holder that writes no output is removed after LQ_STALL_S; a holder that writes every second is
# kept. Short times through the environment; the watcher runs in watchd.
new_dir progress
export LQ_STALL_S=4 LQ_HANG_S=600
q run PG q 1 "pg" --progress "$LQ_DIR/pg.out" -- sh -c 'while :; do :; done' >/dev/null 2>&1 & sleep 1
q run PW q 1 "pw" --progress "$LQ_DIR/pw.out" -- sh -c 'for i in 1 2 3 4 5 6 7 8; do echo $i >> "$0"; sleep 1; done' "$LQ_DIR/pw.out" >/dev/null 2>&1 &
# a waiting take runs the watcher check every LQ_POLL_S (watchd checks only once per 30 s); it gets the lock after both
# slots are free: PG removed by the stall, PW finished
q run WX take 1 "wx" -- true >/dev/null 2>&1 & wait
grep -q "WATCHDOG PG: no output progress" "$LQ_DIR/alerts.log" 2>/dev/null && ok "busy holder without output removed" || bad "PG not removed"
grep -q "WATCHDOG PW" "$LQ_DIR/alerts.log" 2>/dev/null && bad "writing holder PW removed" || ok "writing holder PW kept"
[ ! -f "$LQ_DIR/run.slots/PG" ] && log | grep -q "WATCHDOG free PG" && ok "PG slot freed by the watcher" || bad "PG slot not freed"
unset LQ_STALL_S LQ_HANG_S

# 9. Queue stall: a take holds the lock for 10 s with no progress, a waiter stands behind it; with LQ_QSTALL_S=3 the
# watcher writes one QUEUE STALL line (holder, output unknown). Nothing is killed: the holder finishes.
new_dir qstall
export LQ_QSTALL_S=3 LQ_QSTALL_EVERY_S=1800
q run QH take 1 "qh" -- sleep 10 >/dev/null & sleep 1.5
q run QW q 1 "qw" -- true >/dev/null 2>&1 &
wait  # the waiter QW runs the watcher check itself
n=$(grep -c "QUEUE STALL: 1 waiting, holder QH" "$LQ_DIR/alerts.log" 2>/dev/null)
[ "$n" = 1 ] && ok "one QUEUE STALL line, holder QH, output unknown" || bad "QUEUE STALL lines: $n"
log | grep -q "release QH" && log | grep -q "qtake QW" && ok "holder finished, waiter got its slot" || bad "holder or waiter not served"
grep -q "WATCHDOG QH" "$LQ_DIR/alerts.log" 2>/dev/null && bad "QH was removed" || ok "QH not removed"
unset LQ_QSTALL_S LQ_QSTALL_EVERY_S

echo "rig: $ROOT"
[ "$fails" = 0 ] && { echo "ALL CASES PASSED"; exit 0; } || { echo "FAILURES: $fails"; exit 1; }
exit
}
