#!/usr/bin/env python
"""Stop hook (0.10.50): the orchestrator cannot end the turn over an abandoned working copy.

The failure it stops: a working copy (`git worktree list`) holds uncommitted edits or commits outside the base branch,
has not moved for `orphans.stop_idle_min` minutes, and nothing on the board owns it. The `orphans.py --hook` line was
printed every turn and ignored, so nine tasks stayed on pause for one to three days.

Check (the orchestrator session only, not a subagent):
  1. a working copy other than the main one: uncommitted edits or commits outside the base branch (the same measure as
     `orphans.py`), idle for at least `orphans.stop_idle_min` minutes;
  2. not listed in `<state_dir>/orphans-ignore.txt` (branch or copy name, `*` allowed, `#` - comment);
  3. the board (`paths.board`) has no line that is about this copy's task and either
     - names a live agent: an id of a running attempt of the ladder registry (the agent has not finished), or
     - says "ждёт пользователя: <what>" (waits for the owner, with the reason).
     A line is about the task when it has the task number (a number from the copy name or the branch) or names the
     copy or the branch.
The Stop is blocked once per turn with the list of copies and the three ways out. Switch: `orphans.stop_check`.
Any error - silence (fail-open).
Run: `bash "<plugin>/hooks/run.sh" orphan_stop.py` (Stop).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parents[1] / "scripts"))
import config as _config  # noqa: E402
import transcript as _transcript  # noqa: E402
from config import stop_block_mark, stop_loop_skip  # noqa: E402

NAME = "orphan_stop.py"
NUMBER_RE = re.compile(r"(?<!\d)(\d{2,4})(?!\d)")
HEX_TOKEN_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{8,}(?![0-9a-f])")
OWNER_WAIT_RE = re.compile(r"ж\w{1,3}\s+пользовател\w*\s*:\s*\S|waits? for (the )?owner\s*:\s*\S", re.I)


def task_numbers(*names: str) -> set[str]:
    """Numbers of the task: from the copy name first, then from the branch name."""
    found: set[str] = set()
    for name in names:
        found.update(NUMBER_RE.findall(name or ""))
    return found


def board_lines_for(copy: str, branch: str, nums: set[str], board_text: str) -> list[str]:
    """Board lines about this copy: the task number, the copy name or the branch."""
    out = []
    for line in board_text.splitlines():
        if any(re.search(rf"(?<!\d)#?{n}(?!\d)", line) for n in nums):
            out.append(line)
        elif (copy and copy in line) or (branch and branch != "(detached)" and branch in line):
            out.append(line)
    return out


def covered(lines: list[str], live_ids: set[str]) -> bool:
    """A line with a live agent id (the board writes the first 8 characters) or an owner-wait line with the reason.

    A hex token of 8 or more characters in the line counts when it is a prefix of a live id; a shorter token never does.
    """
    for line in lines:
        if OWNER_WAIT_RE.search(line):
            return True
        for tok in HEX_TOKEN_RE.findall(line):
            if any(aid.startswith(tok) for aid in live_ids):
                return True
    return False


def live_agent_ids(now: float | None = None, hours: float | None = None) -> set[str]:
    """Ids of the agents still running in the ladder registry: running attempts whose agent has not finished.
    0.10.72 (946): a running agent without a finished meta is live while the last line of its journal is younger
    than `stale_stop.ladder_hours` (the same limit; a silent background wait is short of it). No journal - live, as before."""
    import ladder as _ladder  # noqa: E402  (the plugin's registry of executor attempts)
    import time
    now = time.time() if now is None else now
    if hours is None:
        hours = float(_config.load().get("stale_stop.ladder_hours"))
    ids: set[str] = set()
    for row in _ladder._load_all():
        if row.get("outcome") != "running" or not row.get("attempt"):
            continue
        attempt = str(row["attempt"])
        if _ladder.agent_finished(attempt):  # also while it waits on its background work (0.10.56)
            continue
        transcript = _ladder.find_transcript(attempt)
        last = _ladder.last_stamp(transcript) if transcript is not None else None
        if last is not None and (now - last) / 3600 >= hours:
            continue  # the journal is silent past the limit: not live, the age rule of stale_stop names it
        ids.add(attempt)
    return ids


def abandoned(main: Path, now: datetime, idle_min: float, ignore: list[str], board_text: str,
              live_ids: set[str]) -> list[str]:
    """Descriptions of working copies that block the turn. Pure apart from git reads (no state written)."""
    import orphans  # noqa: E402  (worktree listing and measures of scripts/orphans.py)
    ctx = orphans.Ctx(main, now)
    out = []
    for wt in orphans.worktrees(ctx):
        info = orphans.inspect_worktree(ctx, wt)
        if not (info["dirty"] or info["ahead"]) or not info["last"]:
            continue
        idle = ctx.age_min(info["last"])
        copy, branch = info["path"].name, info["branch"]
        if idle < idle_min:
            continue
        if any(fnmatch.fnmatch(copy, p) or fnmatch.fnmatch(branch, p) for p in ignore):
            continue
        if covered(board_lines_for(copy, branch, task_numbers(copy, branch), board_text), live_ids):
            continue
        what = []
        if info["dirty"]:
            what.append(f"{info['dirty']} edits not committed")
        if info["ahead"]:
            what.append(f"{info['ahead']} commits outside {ctx.base}")
        out.append(f"{copy} ({branch}): {', '.join(what)}, idle {int(idle)} min, no live agent or owner-wait line on the board")
    return out


def reason_text(items: list[str], board_rel: str) -> str:
    lines = "\n".join(f"  - {x}" for x in items)
    return ("Abandoned working copies block the end of this turn:\n" + lines + "\n"
            "Do one of these for each copy before the turn ends:\n"
            "  1. launch an agent for its task and write its id on the board line of that task;\n"
            "  2. clean it up (merge or remove the copy, the own-file rules apply);\n"
            f"  3. write a line on the board ({board_rel}) with the task number: \"ждёт пользователя: <what>\", "
            "if the owner must decide.\n"
            "A line in orphans-ignore.txt is the last resort and needs a reason.")


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        if stop_loop_skip(NAME, data) or data.get("agent_id"):
            return
        cfg = _config.load()
        if not cfg.get("orphans.stop_check"):
            return
        if not _transcript.is_orchestrator_session(data.get("transcript_path"), data.get("session_id")):
            return
        cwd = os.environ.get("CLAUDE_PROJECT_DIR") or str(data.get("cwd") or os.getcwd())
        import orphans  # noqa: E402
        main_copy = orphans.find_main(Path(cwd))
        board = main_copy / cfg.get("paths.board")
        board_text = board.read_text(encoding="utf-8", errors="replace") if board.is_file() else ""
        ignore = orphans.load_ignore(orphans.Ctx(main_copy, datetime.now()))
        items = abandoned(main_copy, datetime.now(), float(cfg.get("orphans.stop_idle_min")), ignore, board_text,
                          live_agent_ids())
        if not items:
            return
        stop_block_mark(NAME, data)
        rel = str(cfg.get("paths.board"))
        sys.stdout.write(json.dumps({"decision": "block", "reason": reason_text(items, rel)}))
    except Exception:
        return


if __name__ == "__main__":
    main()
