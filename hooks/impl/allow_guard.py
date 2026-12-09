#!/usr/bin/env python3
"""allow_guard.py - an agent cannot grant itself a one-time permission for a heavy run.

Some projects keep a queue script with an `allow` subcommand: `lockq.sh allow <name> "<reason>" [minutes]` gives a
one-time permission to run heavy work on the owner's own machine. The owner decides that, not the agent. The
project's script checks only the working directory, so a background agent could run `cd` into the main copy and
grant itself the permission.

PreToolUse (Bash | PowerShell), subagent session only (the hook data has `agent_id`): a command that calls a
`lockq` script with the word `allow` in the same command segment is denied with the reason. The main session
passes the command through unchanged. Only the literal words are matched: a subcommand held in a variable is
not seen (the reason in the deny message says so). Never crashes: any error -> exit 0 with no output (fail-open).
Switch: hooks.allow_guard=false in .claude/orchestra.json.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# `lockq` or `lockq.sh` (a path in front is fine) and `allow` as the subcommand, the next word.
ALLOW = re.compile(r"\blockq(?:\.sh)?[\"']?\s+allow(?![\w-])", re.IGNORECASE)

REASON = (
    "A subagent cannot grant the one-time permission for a heavy run on the owner's machine: "
    "the permission is given only by the orchestrator (lockq.sh allow). Report the need to the orchestrator "
    "and wait for its answer."
)


def decide(payload):
    if payload.get("agent_id"):
        if (payload.get("tool_name") or "") not in ("Bash", "PowerShell"):
            return None
        command = (payload.get("tool_input") or {}).get("command") or ""
        if not ALLOW.search(command):
            return None
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": REASON}}
    return None


def _enabled(name):
    """Switch hooks.<name> in .claude/orchestra.json; a settings failure gives the default (enabled)."""
    try:
        import config
        return config.hook_enabled(name)
    except Exception:
        return True


def main():
    if not _enabled("allow_guard"):
        return 0
    try:
        out = decide(json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}"))
        if out:
            print(json.dumps(out, ensure_ascii=True))
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
