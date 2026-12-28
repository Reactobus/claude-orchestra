"""Task 935: the queue watcher must not kill live work as hung during a pause between runs.

watch() in scripts/lockq.sh checks the holder once a minute. Between two runs of a series the tree CPU
reads 0.0, so a single remembered point could land in two pauses and kill a live chain. The holder is killed
only when no CPU change of 3 s or more was seen for LQ_HANG_S seconds in a row.

The test drives the real watch() function (extracted from lockq.sh) with a fake clock, a fake process tree
(pwsh stub = 0.0 CPU) and a fake jobcpu file. Only a private queue folder (tmp_path) is used; no real process
is touched; the stubs replace taskkill and free_holder. LQ_935_SRC points the same cases at an older copy.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

LOCKQ = Path(__file__).resolve().parent.parent / "scripts" / "lockq.sh"
LQ_SRC = Path(os.environ.get("LQ_935_SRC", str(LOCKQ)))


def _find_bash():
    git_bash = Path("C:/Program Files/Git/bin/bash.exe")
    if git_bash.exists():
        return str(git_bash)
    return shutil.which("bash")


BASH = _find_bash()
BASE = 1_800_000_000
pytestmark = pytest.mark.skipif(BASH is None, reason="no bash")

DRIVER = r'''
export LQ_WATCH_S=0 LQ_HANG_S=600
D="$LQ_DIR_T"; M="$D/run.meta"; S="$D/run.slots"; Q="$D/run.queue"; L="$D/run.lock"
mkdir -p "$M" "$S"; : > "$Q"
eval "$(awk '/^watch\(\) \{/{f=1} f{print} f && /^\}/{exit}' "$LQ_SRC")"
owner() { :; }
ev() { :; }
pop() { :; }
taskkill() { :; }
cyg_desc() { :; }
cygpath() { echo "$2"; }
num() { local v; v=$(printf '%s' "$1" | tr -cd '0-9'); printf '%s' "${v:-0}"; }
lq_tree_info() { echo "1 0.0 0"; }
lq_kill_tree() { :; }
lq_mtime() { stat -c %Y "$1" 2>/dev/null; }
free_holder() { echo "FREED $FAKE_NOW"; }
date() { if [ "$1" = "+%s" ]; then echo "$FAKE_NOW"; else command date "$@"; fi; }
echo h935 > "$S/h935"
echo "4242 $(cut -d' ' -f1 "$STEPS" | head -1) 999999 0 -1 0" > "$M/h935"
while read -r T JOB; do
  FAKE_NOW=$T
  if [ "$JOB" = "-" ]; then
    rm -f "$M/h935.jobcpu"
  else
    echo "$JOB" > "$M/h935.jobcpu"; touch -d "@$T" "$M/h935.jobcpu"
  fi
  watch
done < "$STEPS"
'''


def freed_at(tmp_path, steps):
    """steps: (clock seconds, jobcpu value or None) per watcher check. Returns the clock values where a holder was freed."""
    steps_f = tmp_path / "steps.txt"
    # bytes with LF: write_text on Windows adds CR, and "1\r" in the jobcpu file fails the number check
    steps_f.write_bytes("".join(f"{BASE + t} {'-' if j is None else j}\n" for t, j in steps).encode("utf-8"))
    drv = tmp_path / "driver.sh"
    drv.write_bytes(DRIVER.encode("utf-8"))
    env = {**os.environ,
           "LQ_SRC": LQ_SRC.as_posix(),
           "LQ_DIR_T": (tmp_path / "q").as_posix(),
           "STEPS": steps_f.as_posix()}
    r = subprocess.run([BASH, drv.as_posix()], capture_output=True, text=True, encoding="utf-8",
                       env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    return [int(line.split()[1]) - BASE for line in r.stdout.splitlines() if line.startswith("FREED ")]


def test_pause_between_runs_not_killed(tmp_path):
    """a) Two checks land in pauses (tree 0.0), the series grew between them: the holder is not killed."""
    assert freed_at(tmp_path, [(0, None), (300, 200), (600, None)]) == []


def test_flat_cpu_for_whole_window_killed(tmp_path):
    """b) CPU does not move for the whole LQ_HANG_S window: the holder is killed at the end of it."""
    steps = [(t, None) for t in range(0, 601, 60)]
    assert freed_at(tmp_path, steps) == [600]


def test_slow_growth_not_killed(tmp_path):
    """c) +1 s per minute: below 3 s between two checks, but 3 s or more within 10 minutes - not killed."""
    steps = [(t, t // 60) for t in range(0, 601, 60)]
    assert freed_at(tmp_path, steps) == []


def test_falling_sum_not_killed(tmp_path):
    """d) The sum falls (children finished, 100 -> 50 s): that is work, not a hang - not killed."""
    steps = [(t, 100 - t // 12) for t in range(0, 601, 60)]
    assert freed_at(tmp_path, steps) == []
