#!/usr/bin/env python
"""agent_watch.py - the watch over the orchestrator's agents: silent, running too long, context too big.

The shared check (0.10.37). Called from:
  - UserPromptSubmit and SessionStart (main session): `python agent_watch.py` reads the hook JSON from stdin and
    prints `additionalContext` with one line per problem agent: "AGENT CHECK: <id> task <N>: silent 75 min /
    running 4.2 h / context 280k - stop it and hand the part to a new agent";
  - after_compact.py: `attempt_rows()` and `idle_minutes()` for the "agents" block after compaction.

Sources: the ladder journal `<paths.state_dir>/ladder/attempts.jsonl` (an attempt with outcome running and no end),
the agent journal `agent-<id>.jsonl` (its mtime = last activity, its last usage = context size).

Thresholds (orchestra.json): agent_watch.silent_minutes (60), agent_watch.running_hours (3),
agent_watch.repeat_minutes (15 - at most one line per agent in that window). The context condition uses
ladder.context_warn_tokens (300000) x 85%: one number for the owner to change, and the alarm comes before the block.
An agent silent for at least agent_watch.silent_minutes also gets one line in alerts.log of the queue (the same file the
lockq watcher writes), so the stall is visible without the session. Switch: hooks.agent_watch=false.
Never blocks; any error - silence (fail-open). Throttle state: CLAUDE_PLUGIN_DATA/state/agent_watch.json.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def attempt_rows(cfg) -> dict[str, dict]:
    """Last record of each ladder attempt (attempts.jsonl is append-only). Empty dict if there is no journal."""
    path = Path(os.environ.get("LADDER_LIVE") or cfg.path("paths.state_dir") / "ladder") / "attempts.jsonl"
    if not path.is_file():
        return {}
    latest: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except Exception:
            continue
        if isinstance(row, dict) and row.get("attempt"):
            latest[str(row["attempt"])] = row
    return latest


def _started_ts(row: dict) -> float | None:
    raw = str(row.get("started") or "")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def idle_minutes(attempt: str, row: dict, now: float) -> float | None:
    """Minutes since the agent journal last changed; without a journal - since the start of the attempt; None if unknown."""
    import transcript
    journal = transcript.find_subagent_transcript(attempt)
    if journal is not None:
        return (now - journal.stat().st_mtime) / 60
    started = _started_ts(row)
    return None if started is None else (now - started) / 60


def check(cfg, now: float | None = None) -> list[dict]:
    """Problem running agents: dicts with attempt, task, silent_min, running_h, context (tokens); None where the
    condition does not hold. An agent with at least one condition is returned."""
    import transcript
    now = time.time() if now is None else now
    silent_min = float(cfg.get("agent_watch.silent_minutes"))
    running_h = float(cfg.get("agent_watch.running_hours"))
    ctx_limit = int(cfg.get("ladder.context_warn_tokens")) * 0.85
    out = []
    for attempt, row in attempt_rows(cfg).items():
        if row.get("outcome") != "running" or row.get("ended"):
            continue
        journal = transcript.find_subagent_transcript(attempt)
        idle = idle_minutes(attempt, row, now)
        started = _started_ts(row)
        hours = None if started is None else (now - started) / 3600
        ctx = transcript.last_context_tokens(journal) if journal is not None else None
        problem = {
            "attempt": attempt,
            "task": row.get("task"),
            "silent_min": idle if idle is not None and idle >= silent_min else None,
            "running_h": hours if hours is not None and hours >= running_h else None,
            "context": ctx if ctx is not None and ctx > ctx_limit else None,
        }
        if any(problem[k] is not None for k in ("silent_min", "running_h", "context")):
            out.append(problem)
    return out


def describe(problem: dict) -> str:
    parts = []
    if problem["silent_min"] is not None:
        parts.append(f"silent {int(problem['silent_min'])} min")
    if problem["running_h"] is not None:
        parts.append(f"running {problem['running_h']:.1f} h")
    if problem["context"] is not None:
        parts.append(f"context {problem['context'] // 1000}k")
    return (f"AGENT CHECK: {problem['attempt']} task {problem['task']}: " + " / ".join(parts)
            + " - stop it and hand the part to a new agent")


def _throttle_path() -> Path:
    from config import state_dir
    return state_dir() / "agent_watch.json"


def _due(state: dict, attempt: str, now: float, every_s: float) -> bool:
    return now - float(state.get(attempt, 0)) >= every_s


def emit_lines(cfg, now: float | None = None) -> list[str]:
    """The lines for the context of the main session, at most one per agent per agent_watch.repeat_minutes.
    A silent agent (>= agent_watch.silent_minutes) also gets a line in alerts.log of the queue."""
    now = time.time() if now is None else now
    problems = check(cfg, now)
    if not problems:
        return []
    every_s = float(cfg.get("agent_watch.repeat_minutes")) * 60
    path = _throttle_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        state = {}
    lines = []
    silent_min = float(cfg.get("agent_watch.silent_minutes"))
    alerts = cfg.path("paths.state_dir") / "alerts.log"
    for problem in problems:
        if not _due(state, problem["attempt"], now, every_s):
            continue
        state[problem["attempt"]] = now
        lines.append(describe(problem))
        if problem["silent_min"] is not None and problem["silent_min"] >= silent_min and alerts.parent.is_dir():
            with alerts.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.fromtimestamp(now):%Y-%m-%d %H:%M:%S} AGENT SILENT {int(problem['silent_min'])} min: "
                        f"{problem['attempt']} task {problem['task']}\n")
    if lines:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    return lines


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
    except Exception:
        data = {}
    if data.get("agent_id"):  # a subagent session: the check is for the main session only
        return
    from config import hook_enabled, load
    if not hook_enabled("agent_watch"):
        return
    lines = emit_lines(load())
    if not lines:
        return
    event = data.get("hook_event_name") or "UserPromptSubmit"
    text = "AGENTS (check each, act before the next step):\n" + "\n".join(lines)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}},
                     ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # the watch must never break a turn
        pass
    sys.exit(0)
