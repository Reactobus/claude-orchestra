# Heavy-run queue and watcher

When to read: before any heavy step when several sessions work in parallel (a full test run, a benchmark, a
profile, a build), when the queue seems stuck, and before changing the queue itself.

## Why

Several heavy runs at once can overload a workstation, and timings measured next to someone else's run are wrong. The
queue (`scripts/lockq.sh`) makes heavy work go through one shared place, and a watcher removes holders that hang so
a single stuck process cannot block everyone.

## Where state lives

State is kept in `paths.state_dir` of `.claude/orchestra.json` (default `output/orchestrator`; override with
`LQ_DIR`):

| Path | Meaning |
|---|---|
| `run.lock/owner` | holder of the exclusive lock |
| `run.slots/<name>` | holders of shared slots |
| `run.queue` | order of waiters |
| `run.wait/<name>` | per-waiter marker (pid, kind, ceiling, parent pid) |
| `run.meta/<name>` | for the watcher: root pid, start time, ceiling, CPU of the tree at the last check |
| `run.log` | log of all queue events: wait, take, release, `WATCHDOG` |
| `alerts.log` | watcher actions only |
| `load`, `admit.last` | last load measurement and the time of the last slot grant |

## Using the queue

```
bash "<plugin>/scripts/lockq.sh" run <name> take|q <minutes> "<what>" [--port N] -- <command...>
bash "<plugin>/scripts/lockq.sh" status
```

- `take` is the exclusive lock: timing measurements and profiles. It waits until the lock and all slots are free.
  Batch measurements: every `take` stops slot grants until it ends.
- `q` is a slot: test runs, builds, ordinary heavy runs. As many slots at once as the machine load allows (below).
- `--port N` before `--`: the command waits for a server on port N that was started outside `run`; the watcher then
  counts the CPU of that server too. A server started inside the command is seen without `--port`.
- `<minutes>` is an honest ceiling with margin. Split a long series into several `run` calls.
- The lock or slot is always released (a `trap` on exit, including command failure). The exit code is the command's
  exit code.
- Each simultaneous `run` needs its own name. A second `run`, `take` or `qtake` under a name held or awaited by a live
  process is refused at once with exit code 3 and the line `name busy: <name> <who>`. The name of a dead holder or
  waiter is not busy: the watcher removes it.
- Bare `take` / `qtake` and `release` / `qrelease` only when there is no other way. The holder is the calling process
  and the ceiling is `LQ_MAX_MIN` (40) minutes; the watcher does not check hangs for them, so run long work with
  `run`.
- `run` with `q` lowers the priority of the command (BelowNormal on Windows, `renice +5` elsewhere) so the owner's
  windows stay responsive.

## Slots by load

The first waiter in the queue measures the load when it asks for a slot (averaged over 10 s; `LQ_LOAD_S`
sets the window outside Windows). CPU comes from `scripts/lockload.ps1` on Windows (as in Task Manager), `/proc/stat`
on Linux and `top -l 2` on macOS; memory used is `100 - available`: WMI on Windows, `MemAvailable` in `/proc/meminfo`
on Linux, free + inactive + speculative pages from `vm_stat` on macOS. In a container Linux reports the host's memory,
not the container limit. A slot is granted when:

- CPU is below `queue.slots.cpu_max_pct` (default 80), memory below `queue.slots.mem_max_pct` (default 70)
  (`LQ_CPU_ADMIT`, `LQ_RAM_ADMIT` override);
- at least `LQ_COOL_S` (30) s passed since the last grant, so a new run has time to ramp up its load;
- fewer than `LQ_CAP` (6) slots are in use. The first slot is always granted.

A `q` entry may pass a waiting `take` at the head of the queue if the `take` has waited longer than `LQ_PASS_S`
(120) s, slots are busy, and the entry's ceiling ends no later than the latest ceiling among current holders (so the
`take` waits no longer than it would have anyway).

## The watcher

Every waiter runs a check once a minute (`LQ_WATCH_S`); a permanent watcher (`lockq.sh watchd`) does it even when
nobody waits. The check removes a holder, killing its process tree, when:

- it held the lock or slot longer than its ceiling;
- the root process of a `run` died while the lock was not released;
- the CPU time of its live tree grew by less than 3 s in 10 minutes (`LQ_HANG_S`): a hang. A tree whose CPU sum
  drops (children exit) counts as working.
- a `run` started with `--progress <file or folder>` wrote nothing (size and mtimes unchanged) for `queue.stall_min`
  minutes (default 20, `LQ_STALL_S`): the output is the test, not the CPU, so a busy loop without output is removed too.
  Without `--progress` this rule does not apply.

It also raises a queue-stall alert (nothing is killed): when entries wait and nobody got the lock or a slot for
`LQ_QSTALL_S` (1800) s, `alerts.log` gets one `QUEUE STALL` line at most every `LQ_QSTALL_EVERY_S` (1800) s, with the
number of waiters, the holder with its minutes and ceiling, and whether its `--progress` output grows
(`growing`, `not growing`, `unknown` without `--progress`).

It also drops queue entries whose waiting process died or became an orphan, and entries without a `run.wait` marker
after `LQ_NOWAIT_S` (120) s. Each action writes a `WATCHDOG` line to `run.log` and `alerts.log`.

Keep the watcher running permanently:

- Windows: set `queue.watchdog_task` and `hooks/impl/watchd_install.py` (SessionStart) registers a Scheduled Task with
  that name through a shim in the plugin data directory. The shim finds the newest installed plugin version on every
  start, so plugin updates need no re-registration. If the cached plugin version was deleted before the watcher
  started, the shim exits with code 1: check `bash "<plugin>/scripts/lockq.sh" status`.
- Linux and macOS: nothing registers the watcher; run `bash "<plugin>/scripts/lockq.sh" watchd` from cron (`@reboot`), a systemd
  user unit or a launchd agent, with `CLAUDE_PROJECT_DIR` set to the project. (The command is tested; the unit and
  agent files are not provided.)
- One instance only: a second one exits immediately; an instance whose pid is dead is replaced. The heartbeat is
  `watchd.alive` every 30 s.

How the tree is killed: on Windows `taskkill /T /F`; on Linux and macOS the watcher lists the descendants from the
process table (`/proc` or `ps`), stops them all and sends SIGKILL, so a parent cannot start new children in between.

`status` shows the lock owner, slots, the queue, the last load, the watcher heartbeat and the last alerts.

## Builds and tests on another machine

By default `lockq.sh run` refuses (exit code 3) a command that looks like a test run or build when a remote build
machine is configured, and tells you to use `scripts/vm.sh`. This protects the local workstation. What counts as a
build is the extended regular expression in `machines.remote.commands` (default: `pytest`, `cargo build|test|clippy`,
`npm [run] build|test`; set your own build scripts there, empty turns the refusal off). To run such a command locally anyway, start the task
description with `home:`.

The guard is active when `machines.remote.enabled` is true or a `compute.json` exists in the state directory. In
`compute.json`, `{"build_host": "remote", "remote": "off"}` marks the remote machine as unavailable: the refusal then
says so, and local runs need the `home:` prefix.

## Memory

- Per-run cap (Windows only; ignored on Linux and macOS): `scripts/memcap.py` puts the command's whole process tree
  into a Job Object with a memory limit (`LQ_MEM_GB`, default 16; 0 disables). Exceeding the limit fails that one run instead of freezing the machine. It
  also writes the CPU of the whole job to `run.meta/<name>.jobcpu` for the watcher. Set `LQ_PYTHON` to the interpreter
  used for it; without it no cap is applied.
- Memory guard: `scripts/memguard.ps1` is started by the watcher every 2 minutes (a live one exits at once) when
  `page.port` is greater than 0 (Windows only); it keeps the server of that port within a memory budget. Off by default.
  `LQ_NO_MEMGUARD=1` disables it.

## Limit wake-up

`scripts/limitwake.py` runs from the watcher once a minute, but does nothing unless `limitwake.enabled` is true in
`.claude/orchestra.json` (off by default); it reads only this project's session logs (`LQ_NO_LIMITWAKE=1` disables the call). When the account hits a
usage limit, it records the reset time and, after the reset, wakes the stopped sessions.

## Stall wake-up

`scripts/stallwake.py` runs from the watcher once a minute, after `limitwake.py`. It does nothing unless
`stallwake.enabled` is true in `.claude/orchestra.json` (off by default; `LQ_NO_STALLWAKE=1` disables the call). It
reads the ladder journal and this project's agent journals and lists two kinds of agents:

- silent: the ladder attempt is running, the agent has not ended, and its journal has not changed for
  `stallwake.silent_minutes` (40);
- not processed: the agent has ended its turn, the attempt is still open, and the orchestrator sent the agent no
  SendMessage after the agent's last journal write.

If the list is not empty and the last alarm is at least `stallwake.alarm_minutes` (30) old, the watcher writes one
line to `alerts.log` (`STALL ...`) and makes a short `claude -p` call with the tools ListAgents and SendMessage only,
which sends the alarm text to the orchestrator session. No call while the account is on a usage limit (the line is
still written).

Since 0.10.41 the same watch covers two more cases:

- hung on VM: `vm.sh jobs` (one SSH call, polled at most every `stallwake.vm_poll_minutes`, 10; the call has a 20 s
  timeout; the machine not answering is skipped without an alarm) lists each job of the build machine as
  `JOB ws=<name> pid=N age_min=M log_idle_min=K`. A job older than `stallwake.vm_job_minutes` (60) whose log has not
  changed for `stallwake.vm_log_minutes` (30) goes to the alarm as "hung on VM". The log is the newest file under
  `<work>\ws\<name>\output`; a job with no such folder counts its age as the idle time. Off unless
  `stallwake.vm_script` is set to the `vm.sh` path (`stallwake.vm_machines` - one poll per machine with `VM=<name>`, default dev04 and tjs; `stallwake.vm_repo` - the main copy, `CLAUDE_PROJECT_DIR` for the call, where `output/orchestrator/compute.json` lives).
- waiting background: an agent whose journal has a background Bash (run_in_background) or a Monitor still open (no
  `<task-notification>` for it and no TaskStop) is "waiting background", not silent and not unprocessed, up to
  `stallwake.background_minutes` (120). It makes no alarm; the state file `stallwake.json` lists it under `background`.

The "not processed" test is shared with the after-compaction block (`after_compact.finished_unprocessed`).

## Changing the queue

1. The queue file in use is shared by all sessions, so replace it atomically: copy the new version next to it and
   `mv` it over the old one.
2. Check the changes on the test rig: `bash scripts/lockq_test.sh` (set `LQ_PYTHON` to a Python interpreter). The
   rig covers: name collisions, waiter orphans, passing a `take`, the watcher killing a hung tree, jobcpu accounting.
   `bash scripts/queue_selftest.sh` is the short live scenario that CI runs on Windows, Linux and macOS: real load
   measurement, three parallel slots, exit code, the watcher freeing a holder whose process died and killing the tree
   past its ceiling. The platform-specific code is in `scripts/lockq_plat.sh`.
3. After changing the watcher, restart it (kill the old `watchd`; the Scheduled Task or supervisor starts a new one).
4. Do not change the queue while holders are running unless the change is backward compatible with their files
   (`run.wait` line 1 stays the pid).

## Typical failures

- **The queue stands still, nobody holds anything.** A dead entry at the head. `status` and `run.log` show it; the
  watcher drops it within `LQ_NOWAIT_S` or when it sees the waiter is dead. If the watcher itself is not running,
  start it.
- **A holder was killed as hung but was working.** The tree's CPU did not grow for 10 minutes (for example it waits on
  a remote machine or a network). Run it with a longer ceiling, or give it `--port` if it waits for a server, or
  split the work.
- **A heavy command bypassed the queue.** Heavy steps must go through `lockq.sh run`; a bare command can overload the
  machine and skews other sessions' timings.
