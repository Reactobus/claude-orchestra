#!/usr/bin/env python
"""Stop hook: the orchestrator defers a task without a named reason while few agents work.

The failure it stops: the orchestrator puts independent tasks "into the queue" after the current chain, although only
a shared file or a real dependency justifies waiting. Machine load is the run queue's job (lockq.sh), not a reason to
hold a task back.

Check (the orchestrator session only, not a subagent):
  1. the last reply has a deferral phrase (`guard.deferral_words`, regular expressions, any letter case) and a task
     reference (a number such as 466 or #466) on the same line;
  2. that line has no reason: a file path, a "shared file" / "общий файл" phrase, or a dependency phrase
     ("depends on", "зависит от", "waits for", "ждёт", "blocked by");
  3. fewer than `guard.parallel_min` executor attempts are running (the running attempts of the ladder journal,
     `ladder.py`: an attempt whose agent has finished is not running).
Then the Stop is blocked once per turn with the offending lines. Fenced code blocks are skipped.
Switch: `guard.deferral_check` (true). Any error - silence (fail-open).
Run: `bash "<plugin>/hooks/run.sh" deferral_guard.py` (Stop).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import config as _config  # noqa: E402
import transcript as _transcript  # noqa: E402
from config import stop_block_mark, stop_loop_skip  # noqa: E402

NAME = "deferral_guard.py"
TASK_RE = re.compile(r"#\d+|(?<![\w.\-])\d{2,4}(?![\w.]*\d)")
REASON_RE = re.compile(
    r"shared (file|path)|common file|общ\w* (файл|путь)|depends on|dependent on|зависит|зависим|"
    r"\bwaits? for\b|\bждёт|\bждет|blocked by|"
    r"[\w.\-]+/[\w./\-]+|\b[\w\-]+\.(rs|py|md|json|toml|sh|ps1|txt|lock|ya?ml)\b",
    re.I,
)
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _last_text(path: str) -> str:
    """Text of the last assistant reply in the transcript (the Stop payload may lack it)."""
    try:
        lines = _transcript.read_tail_lines(path)[-60:]
    except Exception:
        return ""
    text = ""
    for line in lines:
        try:
            rec = json.loads(line)
        except Exception:
            continue
        msg = rec.get("message") or {}
        if rec.get("type") != "assistant" or not isinstance(msg.get("content"), list):
            continue
        parts = [c.get("text", "") for c in msg["content"] if isinstance(c, dict) and c.get("type") == "text"]
        if any(parts):
            text = "\n".join(parts)
    return text


def offending_lines(text: str, words: list[str]) -> list[str]:
    """Lines that defer a task (phrase and task reference) without a reason on the same line."""
    phrase = re.compile("|".join(f"(?:{w})" for w in words), re.I | re.U) if words else None
    if phrase is None:
        return []
    out = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.strip():
            continue
        if not phrase.search(line) or not TASK_RE.search(line) or REASON_RE.search(line):
            continue
        out.append(line.strip()[:200])
    return out


def running_attempts() -> int:
    """Executor attempts that are still running: the ladder journal minus the agents that have finished."""
    import ladder as _ladder  # noqa: E402  (the ladder journal and transcript lookup)
    count = 0
    for row in _ladder._load_all():
        if row.get("outcome") != "running":
            continue
        if not _ladder.agent_finished(row.get("attempt")):  # also while it waits on its background work (0.10.56)
            count += 1
    return count


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        if stop_loop_skip(NAME, data) or data.get("agent_id"):
            return
        cfg = _config.load()
        if not cfg.get("guard.deferral_check"):
            return
        words = [str(w).strip() for w in (cfg.get("guard.deferral_words") or []) if str(w).strip()]
        text = str(data.get("last_assistant_message") or "") or _last_text(str(data.get("transcript_path") or ""))
        bad = offending_lines(text, words)
        if not bad:
            return
        if not _transcript.is_orchestrator_session(data.get("transcript_path"), data.get("session_id")):
            return
        if running_attempts() >= int(cfg.get("guard.parallel_min")):
            return
        stop_block_mark(NAME, data)
        sys.stdout.write(json.dumps({"decision": "block", "reason": (
            "Deferred work without a named reason: " + " | ".join(bad) + ". Either launch these tasks now (machine "
            "load is the run queue's job: lockq.sh), or name the reason on the same line: a shared file path "
            "(\"shared file <path>\") or a dependency (\"depends on #N\"). Do not defer independent tasks.")}))
    except Exception:
        return


if __name__ == "__main__":
    main()
