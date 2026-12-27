#!/usr/bin/env python
"""Finder of abandoned work: things left unfinished that you would otherwise learn about only from a user's question.

Stdlib only. Read only: writes just its own state file `<state_dir>/orphans-seen.json`.
Finds:
  1. new `WATCHDOG free|drop` lines in `<state_dir>/run.log` (a slot was killed or dropped by the queue watcher);
  2. working copies (`git worktree list`) with uncommitted or unmerged work and no movement for over 60 minutes;
  3. origin branches not merged into main whose last commit is older than 60 minutes (exceptions -
     `<state_dir>/orphans-ignore.txt`, one branch per line, `*` allowed, `#` - comment);
  4. duplicate task numbers (`Tasks/<N>.*` in different copies and branches; duplicates and gaps in
     `<state_dir>/briefs/task-numbers.md`);
  5. the remote build machine (`vm.sh status`, 60 s; only when `machines.remote.enabled`): workspaces without
     processes or movement for over 3 hours, pytest without CPU for over 15 minutes; unreachable - the line
     "remote machine unreachable";
  5b. cross-check with the board `<state_dir>/board.md`: a copy with work or an unmerged branch that is not on the board;
  6. cloud runs from `<state_dir>/cloud-runs.txt` (`<trigger id> <branch> <end YYYY-MM-DD HH:MM> [note]`) whose
     expected end has passed and whose branch is not merged.
Output - at most 12 lines. The same finding is repeated no more often than every 2 hours until it disappears.

    python scripts/orphans.py [--remote] [--hook] [--all] [--no-state]
      --remote    poll the remote machine now (up to 60 s), result goes to the cache `orphans-remote.json`
      --hook      hook mode: a quick pass; if 10 minutes passed since the last remote poll, the poll goes to the
                  background (a separate process) and the remote findings come from the cache
      --all       show everything, without suppressing repeats and without writing state
      --no-state  do not write state (trial run)
Variables for tests: ORPHANS_MAIN (main copy), ORPHANS_NOW ("YYYY-MM-DD HH:MM:SS"), ORPHANS_REMOTE_CMD (command that
prints the remote status; default `vm.sh status`).
State files: orphans-seen.json (what was shown, run.log offset), orphans-remote.json (remote poll cache).
"""
# ruff: noqa: E501
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

MAX_LINES = 12
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks" / "impl"))
from config import load as _load_cfg  # noqa: E402  (project parameters: .claude/orchestra.json)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from gitbash import BashNotFound, find_bash  # noqa: E402  (bash for vm.sh on Windows: Git Bash, not WSL)
_CFG = _load_cfg()
IDLE_MIN = _CFG.get("orphans.idle_minutes")  # a copy or branch without movement
REMOTE_WS_IDLE_MIN = 180  # a remote machine workspace without processes and movement
REMOTE_PYTEST_IDLE_MIN = 15
REPEAT_SEC = 2 * 3600
WATCHDOG_BACKLOG_SEC = 3 * 3600  # first display: only the last 3 hours of the log
WATCHDOG_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) WATCHDOG (free|drop) (\S+?): (.*?)\s*(?:\|.*)?$")


def git(repo: Path, *args: str, timeout: float = 20) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def human(minutes: float) -> str:
    m = int(minutes)
    return f"{m} min" if m < 120 else f"{m // 60} h"


def find_main(start: Path) -> Path:
    env = os.environ.get("ORPHANS_MAIN")
    if env:
        return Path(env)
    common = git(start, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return Path(common).parent if common else start


def default_base(main: Path) -> str:
    """The remote's default branch (origin/master, origin/main...): what 'ahead' and 'merged' are measured against."""
    ref = git(main, "symbolic-ref", "-q", "refs/remotes/origin/HEAD").strip()
    if ref.startswith("refs/remotes/"):
        return ref[len("refs/remotes/"):]
    return "origin/main"


class Ctx:
    def __init__(self, main: Path, now: datetime) -> None:
        self.main = main
        self.now = now
        self.orch = main / _CFG.get("paths.state_dir")
        self.ts = now.timestamp()
        self.base = default_base(main)
        from config import work_branch  # 0.10.66 (task 910): the project's work branch, a second merged-into ref
        work = work_branch(_CFG)
        self.work = "" if work == "main" else f"origin/{work}"

    def age_min(self, unix: float) -> float:
        return (self.ts - unix) / 60


# --- 1. watcher -------------------------------------------------------------------------------------

def check_watchdog(ctx: Ctx, state: dict) -> list[str]:
    log = ctx.orch / "run.log"
    if not log.is_file():
        return []
    size = log.stat().st_size
    offset = state.get("watchdog_offset")
    first = not isinstance(offset, int) or offset > size
    start = 0 if first else offset
    with log.open("rb") as f:
        f.seek(start)
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return []
    state["watchdog_offset"] = start + end + 1
    out = []
    for raw in data[: end + 1].decode("utf-8", errors="replace").splitlines():
        m = WATCHDOG_RE.match(raw)
        if not m:
            continue
        when, kind, name, why = m.groups()
        try:
            t = datetime.strptime(when, "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            continue
        if first and ctx.ts - t > WATCHDOG_BACKLOG_SEC:
            continue
        what = "killed by the watcher" if kind == "free" else "dropped from the queue"
        out.append(f"slot {name} {what} {when[5:16]}: {why} - find out how far it got and restart the unfinished part")
    return out


# --- 2. working copies ------------------------------------------------------------------------------

def worktrees(ctx: Ctx) -> list[dict]:
    items, cur = [], {}
    for line in git(ctx.main, "worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if cur:
                items.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key] = val
    return items[1:]  # the first one is the main copy


def inspect_worktree(ctx: Ctx, wt: dict) -> dict:
    path = Path(wt["worktree"])
    res = {"path": path, "branch": wt.get("branch", "").replace("refs/heads/", "") or "(detached)",
           "dirty": 0, "ahead": 0, "last": 0.0}
    if not path.is_dir():
        return res
    # -z: NUL-separated, paths as is (without quoting: a Cyrillic name is not written as octal escapes);
    # a rename or copy is followed by its old path as a separate field, which is skipped
    fields = [f for f in git(path, "-c", "core.quotepath=false", "status", "--porcelain", "-z").split("\0") if f]
    res["dirty"] = len(fields)
    last = 0.0
    it = iter(fields)
    for entry in it:
        if entry[:1] in ("R", "C") or entry[1:2] in ("R", "C"):
            next(it, None)
        p = path / entry[3:]
        try:
            last = max(last, p.stat().st_mtime)
        except OSError:
            pass
    ahead = git(path, "rev-list", "--count", f"{ctx.base}..HEAD").strip()
    res["ahead"] = int(ahead) if ahead.isdigit() else 0
    if res["ahead"]:
        ct = git(path, "log", "-1", "--format=%ct").strip()
        last = max(last, float(ct) if ct.isdigit() else 0.0)
    res["last"] = last
    return res


def check_worktrees(ctx: Ctx, infos: list[dict]) -> list[tuple[str, str]]:
    out = []
    for i in infos:
        if not (i["dirty"] or i["ahead"]) or not i["last"]:
            continue
        idle = ctx.age_min(i["last"])
        if idle <= IDLE_MIN:
            continue
        what = []
        if i["dirty"]:
            what.append(f"{i['dirty']} edits not committed")
        if i["ahead"]:
            what.append(f"{i['ahead']} commits outside {ctx.base}")
        out.append((f"wt:{i['path'].name}",
                    f"copy {i['path'].name} ({i['branch']}): {', '.join(what)}, idle {human(idle)} - finish and merge, or remove"))
    return out


# --- 2b. cross-check with the board -----------------------------------------------------------------

def check_board(ctx: Ctx, infos: list[dict], branches: list[tuple[str, int, str]],
                reported: set[str]) -> list[tuple[str, str]]:
    """A copy with work or an unmerged branch that is not on the board `board.md`: the task is out of sight."""
    board = ctx.orch / "board.md"
    if not board.is_file():
        return []
    text = board.read_text(encoding="utf-8", errors="replace")
    ignore = load_ignore(ctx)
    out = []
    for i in infos:
        key = f"wt:{i['path'].name}"
        if (i["dirty"] or i["ahead"]) and key not in reported and i["path"].name not in text                 and i["branch"] not in text:
            out.append((f"board:{i['path'].name}", f"copy {i['path'].name} ({i['branch']}) has work but the task is not on the board - "
                                                   "add it to the board and find out who is driving it"))
    for name, _ts, _subj in branches:
        short = name.removeprefix("origin/")
        if f"br:{name}" in reported or short in text or any(fnmatch.fnmatch(short, p) for p in ignore):
            continue
        out.append((f"board:{name}", f"branch {name} is not merged and the task is not on the board - add it to the board or to orphans-ignore.txt"))
    return out


# --- 3. origin branches -----------------------------------------------------------------------------

def load_ignore(ctx: Ctx) -> list[str]:
    f = ctx.orch / "orphans-ignore.txt"
    if not f.is_file():
        return []
    return [s.strip() for s in f.read_text(encoding="utf-8", errors="replace").splitlines()
            if s.strip() and not s.strip().startswith("#")]


def _no_merged(ctx: Ctx, ref: str) -> list[tuple[str, int, str]]:
    fmt = "%(refname:short)\t%(committerdate:unix)\t%(subject)"
    out = git(ctx.main, "for-each-ref", f"--no-merged={ref}", "refs/remotes/origin", f"--format={fmt}")
    res = []
    for line in out.splitlines():
        name, _, rest = line.partition("\t")
        ts, _, subj = rest.partition("\t")
        if name in ("origin", "origin/HEAD", ctx.base, ctx.work) or not ts.isdigit():
            continue
        res.append((name, int(ts), subj))
    return res


def unmerged_branches(ctx: Ctx) -> list[tuple[str, int, str]]:
    """Origin branches merged into neither the base nor the work branch (0.10.66: a branch merged into the work
    branch counts as merged for the project)."""
    res = _no_merged(ctx, ctx.base)
    if ctx.work:
        kept = {name for name, _ts, _subj in _no_merged(ctx, ctx.work)}
        res = [row for row in res if row[0] in kept]
    return res


def check_branches(ctx: Ctx, branches: list[tuple[str, int, str]], infos: list[dict]) -> list[tuple[str, str]]:
    ignore = load_ignore(ctx)
    active = {i["branch"] for i in infos if i["last"] and ctx.age_min(i["last"]) <= IDLE_MIN}
    out = []
    for name, ts, subj in branches:
        short = name.removeprefix("origin/")
        if any(fnmatch.fnmatch(short, p) or fnmatch.fnmatch(name, p) for p in ignore) or short in active:
            continue
        idle = ctx.age_min(ts)
        if idle <= IDLE_MIN:
            continue
        out.append((f"br:{name}", f"branch {name} is not merged into main, last commit {human(idle)} ago ({subj[:50]}) - "
                                  "merge or delete it (or add a line to orphans-ignore.txt)"))
    return out


# --- 4. task numbers --------------------------------------------------------------------------------

TASK_DIR = re.compile(r"^(\d+)\.")


def tasks_in_tree(ctx: Ctx, ref: str) -> set[str]:
    return {n for n in git(ctx.main, "ls-tree", "-z", "--name-only", f"{ref}:{_CFG.get('paths.tasks_dir')}").split("\0") if TASK_DIR.match(n)}


def words(s: str) -> set[str]:
    return {w[:4] for w in re.findall(r"[0-9a-z\u0430-\u044f\u0451]{4,}", s.lower().replace("_", " "))}


def check_task_numbers(ctx: Ctx, infos: list[dict], branches: list[tuple[str, int, str]]) -> list[tuple[str, str]]:
    where: dict[str, set[str]] = {}  # folder -> where it lives
    in_main = tasks_in_tree(ctx, ctx.base)
    for n in in_main:
        where.setdefault(n, set()).add(ctx.base)
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda b: (b[0], tasks_in_tree(ctx, b[0])), branches))
    for name, names in results:
        for n in names - in_main:
            where.setdefault(n, set()).add(name)
    for i in infos:
        d = i["path"] / _CFG.get("paths.tasks_dir")
        if d.is_dir():
            for n in os.listdir(d):
                if TASK_DIR.match(n) and n not in in_main:
                    where.setdefault(n, set()).add(i["path"].name)
    by_num: dict[int, set[str]] = {}
    for n in where:
        by_num.setdefault(int(TASK_DIR.match(n).group(1)), set()).add(n)
    out = []
    for num, names in sorted(by_num.items()):
        if len(names) > 1:
            parts = "; ".join(f"{n} in {', '.join(sorted(where[n]))}" for n in sorted(names))
            out.append((f"num:dup:{num}", f"task number {num} is used twice: {parts} - renumber one of them"))
    reg = ctx.orch / "briefs" / "task-numbers.md"
    rows: dict[int, list[str]] = {}
    if reg.is_file():
        for line in reg.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\|\s*(\d+)\s*\|(.*)\|\s*$", line)
            if m:
                rows.setdefault(int(m.group(1)), []).append(m.group(2))
    for num, texts in sorted(rows.items()):
        if len(texts) > 1:
            out.append((f"num:row:{num}", f"number {num} is recorded {len(texts)} times in task-numbers.md - check and fix"))
    if reg.is_file():
        for num, names in sorted(by_num.items()):
            new = [n for n in names if n not in in_main]
            if not new or num < 100:
                continue
            if num not in rows:
                out.append((f"num:miss:{num}", f"task {new[0]} is not recorded in task-numbers.md - record the number"))
            elif not any(words(new[0]) & words(t) for t in rows[num]):
                out.append((f"num:other:{num}", f"number {num} in task-numbers.md describes a different task than folder {new[0]} - check"))
    return out


# --- 5. remote build machine ------------------------------------------------------------------------

# vm.sh status makes several ssh calls: in practice the answer took ~30 s from a live machine, 10 s gave false alarms.
# The poll in the hook runs in the background, so a longer wait is fine.
REMOTE_TIMEOUT_SEC = 60


def check_remote(ctx: Ctx) -> list[tuple[str, str]]:
    try:
        if not _CFG.get("machines.remote.enabled"):
            return []  # no remote machine connected in .claude/orchestra.json (machines.remote.enabled)
    except OSError:
        pass
    try:
        bash = find_bash()
    except BashNotFound:
        bash = "bash"  # no Git Bash: the call fails below and the check reports the remote machine as down
    # The script runs only when the owner names it in the user settings (env ORCHESTRA_VM_SCRIPT in ~/.claude/settings.json).
    # A copy of vm.sh inside the project is never run: a repository must not choose the code that runs on this machine.
    vm = os.environ.get("ORCHESTRA_VM_SCRIPT", "")
    if not vm and not os.environ.get("ORPHANS_REMOTE_CMD"):
        return [("remote:config", "remote machine is enabled, but ORCHESTRA_VM_SCRIPT (path to the plugin's scripts/vm.sh, "
                 "set in ~/.claude/settings.json env) is not - the remote check is skipped")]
    cmd = os.environ.get("ORPHANS_REMOTE_CMD") or f'"{bash}" "{vm}" status'
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=REMOTE_TIMEOUT_SEC, check=False)
        text = r.stdout
        ok = r.returncode == 0 and bool(text.strip())
    except (OSError, subprocess.SubprocessError):
        ok, text = False, ""
    if not ok:
        return [("remote:down", f"remote machine unreachable (vm.sh status did not answer within {REMOTE_TIMEOUT_SEC} s) - check the server, "
                                "jobs there may have stopped")]
    out = []
    # Permanent workspaces - a line `remote:<name>` in orphans-ignore.txt.
    ignore = load_ignore(ctx)
    for line in text.splitlines():
        m = re.match(r"^WS (\S+) ref=\[(.*?)\] idle_min=(\d+) procs=(\d+)", line)
        if m and any(fnmatch.fnmatch(f"remote:{m.group(1)}", p) for p in ignore):
            continue
        if m and int(m.group(4)) == 0 and int(m.group(3)) > REMOTE_WS_IDLE_MIN:
            out.append((f"remote:ws:{m.group(1)}", f"remote machine: workspace {m.group(1)} ({m.group(2) or '?'}) without processes and movement for "
                                                   f"{human(int(m.group(3)))} - vm.sh clean {m.group(1)} if the agent has finished"))
        m = re.match(r"^PROC ws=(\S+) pid=(\d+) (\S+) cpu_idle_min=(\d+) :: (.*)$", line)
        if m and "pytest" in m.group(5) and int(m.group(4)) > REMOTE_PYTEST_IDLE_MIN:
            out.append((f"remote:pt:{m.group(2)}", f"remote machine: pytest (pid {m.group(2)}, workspace {m.group(1)}) without CPU for {human(int(m.group(4)))} - "
                                                   "hung, kill and restart it"))
    return out


# --- 6. cloud runs ----------------------------------------------------------------------------------

def check_cloud(ctx: Ctx) -> list[tuple[str, str]]:
    f = ctx.orch / "cloud-runs.txt"
    if not f.is_file():
        return []
    out = []
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^(\S+)\s+(\S+)\s+(\d{4}-\d\d-\d\d[ T]\d\d:\d\d)\s*(.*)$", line)
        if not m:
            continue
        tid, branch, end, note = m.groups()
        try:
            t = datetime.strptime(end.replace("T", " "), "%Y-%m-%d %H:%M").timestamp()
        except ValueError:
            continue
        if ctx.ts < t:
            continue
        ref = f"origin/{branch}"
        if git(ctx.main, "rev-parse", "--verify", "-q", ref).strip():
            merged = subprocess.run(["git", "-C", str(ctx.main), "merge-base", "--is-ancestor", ref, ctx.base],
                                    capture_output=True, check=False).returncode == 0
            if merged:
                continue
            why = "the branch is not merged"
        else:
            why = "no such branch in origin (not pushed, or already merged - then delete the line from cloud-runs.txt)"
        out.append((f"cloud:{tid}", f"cloud run {tid} ({branch}) should have ended {end[5:]}, {why} {note[:40]} - "
                                     f"collect the result, merge it, remove the line from cloud-runs.txt"))
    return out


# --- assembly ---------------------------------------------------------------------------------------

REMOTE_POLL_SEC = 600
REMOTE_CACHE_MAX_SEC = 3600


def remote_cache_path(ctx: Ctx) -> Path:
    return ctx.orch / "orphans-remote.json"


def read_remote_cache(ctx: Ctx) -> dict:
    try:
        data = json.loads(remote_cache_path(ctx).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_remote_cache(ctx: Ctx, ts: float, findings: list) -> None:
    f = remote_cache_path(ctx)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ts": ts, "findings": findings}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
    except OSError:
        pass


def refresh_remote(ctx: Ctx) -> None:
    write_remote_cache(ctx, ctx.ts, [list(x) for x in check_remote(ctx)])


def spawn_remote_refresh(ctx: Ctx) -> None:
    cache = read_remote_cache(ctx)
    ts = cache.get("ts")
    if isinstance(ts, (int, float)) and ctx.ts - ts < REMOTE_POLL_SEC:
        return
    write_remote_cache(ctx, ctx.ts, cache.get("findings") or [])  # stamp before launch: a second process does not start
    flags = 0
    if sys.platform == "win32":
        # NEW_PROCESS_GROUP | NO_WINDOW, without DETACHED_PROCESS: with it NO_WINDOW has no effect, and python.exe
        # from .venv (a launcher) gives the real python a new visible console window, which flashed on screen
        flags = 0x00000200 | 0x08000000
    try:
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--remote-refresh"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True,
                         env={**os.environ, "ORPHANS_NOW": ctx.now.strftime("%Y-%m-%d %H:%M:%S")} if os.environ.get("ORPHANS_NOW") else None)
    except OSError:
        pass


def collect(ctx: Ctx, state: dict) -> tuple[list[str], list[tuple[str, str]]]:
    events = check_watchdog(ctx, state)
    wts = worktrees(ctx)
    with ThreadPoolExecutor(8) as ex:
        infos = list(ex.map(lambda w: inspect_worktree(ctx, w), wts))
        branches = unmerged_branches(ctx)
        found = check_worktrees(ctx, infos) + check_branches(ctx, branches, infos)
        found += check_task_numbers(ctx, infos, branches) + check_cloud(ctx)
        found += check_board(ctx, infos, branches, {k for k, _ in found})
    cache = read_remote_cache(ctx)
    if isinstance(cache.get("ts"), (int, float)) and ctx.ts - cache["ts"] < REMOTE_CACHE_MAX_SEC:
        found += [(k, t) for k, t in cache.get("findings") or []]
    return events, found


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--remote", action="store_true")
    ap.add_argument("--hook", action="store_true")
    ap.add_argument("--remote-refresh", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--no-state", action="store_true")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    now_s = os.environ.get("ORPHANS_NOW")
    now = datetime.strptime(now_s, "%Y-%m-%d %H:%M:%S") if now_s else datetime.now()
    # Start from the PROJECT folder (CLAUDE_PROJECT_DIR / the hook's cwd), not the plugin folder: otherwise the
    # plugin's own copies show up.
    proj_start = _CFG.get("project.main_copy") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    main_repo = find_main(Path(proj_start))
    ctx = Ctx(main_repo, now)
    if args.remote_refresh:
        refresh_remote(ctx)
        return
    if args.remote:
        refresh_remote(ctx)
    elif args.hook:
        spawn_remote_refresh(ctx)
    sfile = ctx.orch / "orphans-seen.json"
    try:
        state = json.loads(sfile.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    persist = not (args.all or args.no_state)
    if args.all:
        state = {k: v for k, v in state.items() if k != "watchdog_offset"}
    events, found = collect(ctx, state)
    shown_old = state.get("shown") if isinstance(state.get("shown"), dict) else {}
    shown_new: dict[str, float] = {}
    lines = list(events)
    for key, text in found:
        last = shown_old.get(key)
        if args.all or not isinstance(last, (int, float)) or ctx.ts - last >= REPEAT_SEC:
            lines.append(text)
            shown_new[key] = ctx.ts
        else:
            shown_new[key] = last
    state["shown"] = shown_new
    if persist:
        try:
            sfile.parent.mkdir(parents=True, exist_ok=True)
            tmp = sfile.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, sfile)
        except OSError:
            pass
    if len(lines) > MAX_LINES:
        extra = len(lines) - (MAX_LINES - 1)
        lines = lines[: MAX_LINES - 1] + [f"... and {extra} more findings: python scripts/orphans.py --all"]
    for line in lines:
        print(line)


if __name__ == "__main__":
    t0 = time.time()
    main()
    if os.environ.get("ORPHANS_TIME"):
        print(f"[{time.time() - t0:.2f} s]", file=sys.stderr)
