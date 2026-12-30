#!/usr/bin/env python
"""Stop hook (0.10.54): the orchestrator cannot end the turn over stale ladder attempts or unmerged origin branches.

The failure it stops: after a context compaction the orchestrator saw "agent finished, not processed" once and went on.
Thirteen ladder attempts stayed in `running` for days after their agents had finished, and seven branches on origin
were never merged and were named nowhere. Both lists were printed by hooks that only remind, and nothing blocked the end.

Check (the orchestrator session only, not a subagent):
  1. a ladder attempt with outcome running whose agent has finished (the same test as after_compact.py:
     the field `ended` is set), or that started more than `stale_stop.ladder_hours` hours ago with no live agent;
  2. a branch of origin that is not merged into origin/main (`git branch -r --no-merged origin/main`), not matched by a
     line of `<state_dir>/orphans-ignore.txt`, and not named by any board line (`paths.board`) that holds a live agent id.
A live agent is a running ladder attempt whose agent journal has no end (see orphan_stop.live_agent_ids).
The Stop is blocked once per turn with the list and the ways out. Switch: `stale_stop.check`.
Any error - silence (fail-open).
Run: `bash "<plugin>/hooks/run.sh" stale_stop.py` (Stop).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parents[1] / "scripts"))
import after_compact as _after_compact  # noqa: E402  (the one test of "agent finished, not processed")
import config as _config  # noqa: E402
import transcript as _transcript  # noqa: E402
from config import stop_block_mark, stop_loop_skip  # noqa: E402

NAME = "stale_stop.py"
HEX_TOKEN_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{8,}(?![0-9a-f])")


def _started(row: dict) -> float | None:
    """Unix time of the attempt start (the registry writes ISO time with Z); None when unreadable."""
    raw = str(row.get("started") or "")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def ladder_items(rows: list[dict], now: float, hours: float, live_ids: set[str]) -> list[str]:
    """Running ladder attempts that block: the agent has finished, or the attempt is older than `hours` and no agent is live."""
    out = []
    for row in rows:
        if row.get("outcome") != "running" or not row.get("attempt"):
            continue
        attempt, task = str(row["attempt"]), row.get("task")
        if _after_compact.finished_unprocessed(row):
            out.append(f"ladder attempt {attempt} (task {task}): the agent has finished, the attempt is still running")
            continue
        started = _started(row)
        if started is None or attempt in live_ids:
            continue
        age_h = (now - started) / 3600
        if age_h >= hours:
            out.append(f"ladder attempt {attempt} (task {task}): running for {age_h:.1f} h, no live agent")
    return out


def live_on_board(lines: list[str], live_ids: set[str]) -> bool:
    """A board line carries a live agent: a hex token of 8 or more characters that starts a live id (the board writes 8)."""
    for line in lines:
        for tok in HEX_TOKEN_RE.findall(line):
            if any(aid.startswith(tok) for aid in live_ids):
                return True
    return False


def branch_items(main: Path, now: datetime, board_text: str, ignore: list[str], live_ids: set[str]) -> list[str]:
    """Origin branches not merged into origin/main that nothing covers. Reads git only; writes nothing."""
    import orphans  # noqa: E402  (unmerged origin branches, orphans-ignore.txt)
    ctx = orphans.Ctx(main, now)
    board = board_text.splitlines()
    out = []
    for name, _ts, _subj in orphans.unmerged_branches(ctx):
        short = name.removeprefix("origin/")
        if any(fnmatch.fnmatch(short, p) or fnmatch.fnmatch(name, p) for p in ignore):
            continue
        lines = [ln for ln in board if short in ln]
        if live_on_board(lines, live_ids):
            continue
        into = " or ".join(x for x in (ctx.base, ctx.work) if x)  # 0.10.66: the work branch counts too
        out.append(f"branch {name}: not merged into {into}, no live agent on the board, not in orphans-ignore.txt")
    return out


def reason_text(items: list[str], state_rel: str, close_cmd: str) -> str:
    lines = "\n".join(f"  - {x}" for x in items)
    return ("Stale work blocks the end of this turn:\n" + lines + "\n"
            "Do one of these for each item before the turn ends:\n"
            f"  1. ladder attempt: close it, e.g. `{close_cmd} <attempt> --outcome accepted|escalated|abandoned` "
            "(with the flags the ladder hook shows);\n"
            f"  2. branch: merge it, or save its patch to {state_rel}/archive/branches, delete the branch, or write a line "
            f"with the reason in {state_rel}/orphans-ignore.txt.\n"
            "A line in orphans-ignore.txt is the last resort and needs a reason.")


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        if stop_loop_skip(NAME, data) or data.get("agent_id"):
            return
        cfg = _config.load()
        if not cfg.get("stale_stop.check"):
            return
        if not _transcript.is_orchestrator_session(data.get("transcript_path"), data.get("session_id")):
            return
        cwd = os.environ.get("CLAUDE_PROJECT_DIR") or str(data.get("cwd") or os.getcwd())
        import orphans  # noqa: E402
        import orphan_stop  # noqa: E402  (live agents of the ladder registry)
        import ladder  # noqa: E402
        main_copy = orphans.find_main(Path(cwd))
        now = datetime.now(timezone.utc).timestamp()
        board = main_copy / cfg.get("paths.board")
        board_text = board.read_text(encoding="utf-8", errors="replace") if board.is_file() else ""
        ignore = orphans.load_ignore(orphans.Ctx(main_copy, datetime.now()))
        live = orphan_stop.live_agent_ids(hours=float(cfg.get("stale_stop.ladder_hours")))
        items = ladder_items(ladder._load_all(), now, float(cfg.get("stale_stop.ladder_hours")), live)
        items += branch_items(main_copy, datetime.now(), board_text, ignore, live)
        if not items:
            return
        stop_block_mark(NAME, data)
        sys.stdout.write(json.dumps({"decision": "block",
                                     "reason": reason_text(items, str(cfg.get("paths.state_dir")),
                                                           ladder.close_command())}))
    except Exception:
        return


if __name__ == "__main__":
    main()
