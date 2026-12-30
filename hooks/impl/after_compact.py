"""SessionStart (matcher compact): after context compaction, remind what to restore.

After compaction the orchestrator stopped watching and did not re-read its own rules.
The skill text does not come back into context after compaction, so the recovery steps are supplied by this hook.
Paths (board, state folder, watcher name) come from .claude/orchestra.json. Fail-open: any error - silence.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

MAX_AGENT_LINES = 12
TIME_BUDGET_S = 2.5  # the "agents" block takes at most 3 s together with the rest of the hook


def finished_unprocessed(row: dict) -> bool:
    """The agent has ended its turn and the ladder attempt is still open (outcome running): the orchestrator has not
    processed the report yet. One test for this block and for scripts/stallwake.py (0.10.40).
    The agent's journal decides when it is known. A resumed agent that works again is not finished;
    a finished one is finished again after a resume (its second report is not processed either). The field ended
    is the fallback when the journal says nothing."""
    if row.get("outcome") != "running":
        return False
    try:
        import ladder  # the plugin's registry: find_transcript, turn_state
        state, _ended = ladder.turn_state(ladder.find_transcript(row.get("attempt")))
    except Exception:
        state = None  # fail-open to the field ended
    if state == "working":
        return False
    if state == "finished":
        return True
    return bool(row.get("ended"))


def agent_lines(cfg, now: float | None = None) -> list[str]:
    """The "agents" block (0.7.7): ladder attempts still in running that have already ended (field ended) or
    are silent: the agent journal has not changed for longer than `after_compact.silent_minutes`.
    The rows and the idle time come from the shared module agent_watch (0.10.37)."""
    import agent_watch
    started = time.monotonic()
    now = time.time() if now is None else now
    silent = float(cfg.get("after_compact.silent_minutes"))
    lines: list[str] = []
    for attempt, row in agent_watch.attempt_rows(cfg).items():
        if time.monotonic() - started > TIME_BUDGET_S or len(lines) >= MAX_AGENT_LINES:
            break
        if row.get("outcome") != "running":
            continue
        task = row.get("task")
        if finished_unprocessed(row):
            lines.append(f"agent finished, not processed: {attempt}, task {task}")
            continue
        idle_min = agent_watch.idle_minutes(attempt, row, now)
        if idle_min is not None and idle_min >= silent:
            lines.append(f"agent silent for {int(idle_min)} min: {attempt}, task {task}")
    return lines


AGENT_BOUNDARY_FRESH_S = 30  # a subagent's compaction boundary is written just before this hook runs
AGENT_JOURNAL_MTIME_S = 120  # only subagent journals changed this recently are read
AGENT_SCAN_LIMIT = 20  # the newest journals by mtime; a session folder may hold hundreds of them


def _boundary_time(entry: dict) -> float | None:
    """Epoch seconds of a journal line's timestamp (ISO, UTC "Z"); None if it has no readable timestamp."""
    from datetime import datetime
    raw = entry.get("timestamp")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _last_boundary(entries) -> float | None:
    """Time of the last compact_boundary in the given journal entries; None if there is none."""
    last = None
    for entry in entries:
        if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
            ts = _boundary_time(entry)
            if ts is not None and (last is None or ts > last):
                last = ts
    return last


def is_subagent_compaction(data: dict, now: float | None = None) -> bool:
    """True only on a positive sign that this SessionStart(compact) is a subagent's (0.10.67).

    Positive sign: an explicit `agent_id` in the input, or a subagent journal of this session (`<journal folder>/
    <session_id>/subagents/*.jsonl`) changed in the last AGENT_JOURNAL_MTIME_S seconds whose last compact_boundary is
    not older than AGENT_BOUNDARY_FRESH_S and is newer than the last boundary of the main journal (if there is one).
    Every other case - no main boundary, an old main boundary without a fresh subagent boundary, no subagent folder,
    any read error - is False: the caller keeps the main-session behaviour (the mark is set), so a boundary that is
    not written yet never weakens the gate of the main session."""
    if data.get("agent_id"):
        return True
    try:
        import transcript
        path = data.get("transcript_path")
        sid = data.get("session_id")
        if not path or not sid or not os.path.isfile(path):
            return False
        now = time.time() if now is None else now
        folder = Path(path).parent / str(sid) / "subagents"
        if not folder.is_dir():
            return False
        recent = []
        for journal in folder.glob("*.jsonl"):
            try:
                mtime = journal.stat().st_mtime
            except OSError:
                continue
            if now - mtime <= AGENT_JOURNAL_MTIME_S:
                recent.append((mtime, journal))
        recent.sort(reverse=True)
        main_last = _last_boundary(transcript.iter_entries(transcript.read_tail_lines(path)))
        for _, journal in recent[:AGENT_SCAN_LIMIT]:
            agent_last = _last_boundary(transcript.iter_entries(transcript.read_tail_lines(str(journal))))
            if agent_last is None or now - agent_last > AGENT_BOUNDARY_FRESH_S:
                continue
            if main_last is None or agent_last > main_last:
                return True
    except Exception:
        return False
    return False


def executor_text() -> str:
    """The recovery line for a subagent: the orchestrator steps and the agents block are not for it."""
    return ("CONTEXT WAS JUST COMPACTED. Before answering or waiting, restore your working state.\n"
            "If you are an executor: open your task checklist, the \"Where we stopped\" block, and continue from it;\n"
            "check that your own background waits (queue, Monitor) are still alive.")


def steps(cfg) -> str:
    from config import work_branch  # 0.10.66: the work branch is a merged-into ref too
    work = work_branch(cfg)
    board = cfg.get("paths.board")
    state = cfg.get("paths.state_dir")
    return f"""CONTEXT WAS JUST COMPACTED. Before answering or waiting, restore your working state.

If you are the orchestrator (main session, handing tasks to agents):
1. Re-read the orchestra-kit:orchestrator skill in full and the project rules (CLAUDE.md): their text is gone after compaction.
2. Read the board {board} (live board: tasks, agents, models, what we wait for) and compare it with your summary;
   fix any mismatch on the board.
3. Watching: check that the queue watcher is alive (`bash "<plugin>/scripts/lockq.sh" status`: watcher heartbeat) and that
   {state}/run.log and alerts.log are being watched; if not, or about to expire - set them up again. Same for timers
   and reminders of cloud runs.
4. Notifications that arrived during compaction: process every agent "completed" (merge, clean up, reply),
   not only the last one. `bash "<plugin>/scripts/lockq.sh" status` shows who holds slots and whom the watcher killed.
5. Agent branches not merged into main or into the work branch {work}: `git fetch -q origin && git branch -r --no-merged origin/main`
   and `git branch -r --no-merged origin/{work}`.
6. Tell the user in one line: what was restored, what was found abandoned; for every task - agent and model.

If you are an executor: open your task checklist, the "Where we stopped" block, and continue from it;
check that your own background waits (queue, Monitor) are still alive."""


def ladder_block(cfg) -> str:
    """The model ladder in the text itself: the rules must be in the context without reading the file.
    Step 1-15 = model and effort (the project's model ladder rules, see the plugin README); the starting step per class
    from ladder.class_start."""
    starts = cfg.get("ladder.class_start") or {}
    start_txt = ", ".join(f"{k}={v}" for k, v in sorted(starts.items())) or "none (every class starts at step 1)"
    return "\n".join([
        "MODEL LADDER (every agent launch: LADDER: task=<N> class=<id> step=<1-15>, model and effort from the step):",
        "step  | model  | effort",
        "1-5   | haiku  | low, medium, high, xhigh, max",
        "6-10  | sonnet | low, medium, high, xhigh, max",
        "11-15 | opus   | low, medium, high, xhigh, max",
        f"starting step by class (ladder.class_start): {start_txt}",
        "Choose the class and step by the table and the class start; do not pick the model by eye.",
    ])


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8-sig', 'replace') or '{}')
    except Exception:
        data = {}
    if data.get("source", "compact") != "compact":
        return
    from config import load
    cfg = load()
    if is_subagent_compaction(data):
        # 0.10.67: a subagent's compaction is not the orchestrator's: no mark, no orchestrator text
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": executor_text()}}, ensure_ascii=False))
        return
    try:
        import compact_skill_gate
        import transcript
        # only an orchestrator session gets the mark; no transcript or an error - no mark
        if transcript.is_orchestrator_session(data.get("transcript_path"), data.get("session_id")):
            compact_skill_gate.set_mark(data.get("session_id"))  # the gate blocks launches until the skill is re-read
    except Exception:
        pass  # fail-open: the mark is a safety net, not a reason to stay silent
    text = steps(cfg) + "\n\n" + ladder_block(cfg)
    try:
        lines = agent_lines(cfg)
        if lines:
            text += "\n\nAGENTS (check and process before the next step):\n" + "\n".join(lines)
    except Exception:
        pass  # fail-open: the agents block must not hinder the recovery steps
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                             "additionalContext": text}}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
