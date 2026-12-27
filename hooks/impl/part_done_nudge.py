#!/usr/bin/env python
"""part_done_nudge.py - reminder to a subagent after a part is merged into main (0.7.7).

Why: after "merged" an agent with a bloated context takes the next part on the same context - and every request is
expensive. The hook reminds it to write "Where we stopped" and finish with a report.

Hook: PostToolUse for Bash and PowerShell. Fires only for a subagent (`agent_id` is in the hook data). Condition: the command is a
git push to main, the output confirms the push (`-> main`, no `rejected`/`error`/`fatal`) and the agent context is above
`ladder.context_warn_tokens` (300000). Reply - additionalContext. Otherwise silent.

Switch: `hooks.part_done_nudge` (off by default, like context_guard). A failure - silence (fail-open).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import config
import transcript

def push_res(cfg) -> tuple[re.Pattern, re.Pattern]:
    """0.10.66 (task 910): patterns of a push to the project's work branch (git.work_branch; main by default):
    (the push command, the push output)."""
    name = re.escape(config.work_branch(cfg))
    return (re.compile(rf"\bgit\s+push\b.*(\b{name}\b|:{name}\b|HEAD:{name}\b)"), re.compile(rf"->\s*{name}\b"))
FAIL_RE = re.compile(r"rejected|error|fatal|failed", re.IGNORECASE)
DEFAULT_WARN_TOKENS = 300000


def _response_text(resp) -> str:
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        return "\n".join(str(resp.get(k) or "") for k in ("stdout", "stderr", "output"))
    return ""


def _transcript(data: dict) -> Path | None:
    """This subagent's journal: the path from the hook data if it is its own file, otherwise a lookup by id."""
    agent_id = data.get("agent_id")
    tp = data.get("transcript_path")
    if isinstance(tp, str) and os.path.basename(tp) == f"agent-{agent_id}.jsonl" and os.path.isfile(tp):
        return Path(tp)
    return transcript.find_subagent_transcript(agent_id)


def _warn_tokens(cfg) -> int:
    try:
        return int(cfg.get("ladder.context_warn_tokens")) if cfg else DEFAULT_WARN_TOKENS
    except Exception:
        return DEFAULT_WARN_TOKENS


def decide(data: dict, cfg=None) -> dict | None:
    if not isinstance(data, dict) or not data.get("agent_id"):
        return None
    if data.get("tool_name") not in ("Bash", "PowerShell"):
        return None
    cmd = (data.get("tool_input") or {}).get("command") or ""
    if not isinstance(cmd, str) or not push_res(cfg)[0].search(cmd):
        return None
    out = _response_text(data.get("tool_response"))
    if not push_res(cfg)[1].search(out) or FAIL_RE.search(out):
        return None
    ctx = transcript.last_context_tokens(_transcript(data))
    if ctx is None or ctx <= _warn_tokens(cfg):
        return None
    text = (f"part merged, context {ctx // 1000}k tokens: write a \"Where we stopped\" block in the CHECKLIST describing "
            "the next part and finish with a report; do not start the next part")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}


def _enabled() -> bool:
    try:
        return bool(config.hook_enabled("part_done_nudge"))
    except Exception:
        return False


def main() -> int:
    try:
        if not _enabled():
            return 0
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        try:
            cfg = config.load()
        except Exception:
            cfg = None
        out = decide(data, cfg)
    except Exception:
        return 0  # fail-open
    if out is not None:
        sys.stdout.write(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
