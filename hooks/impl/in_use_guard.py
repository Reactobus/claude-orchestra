#!/usr/bin/env python3
"""in_use_guard.py - who is using the object right now (PreToolUse Bash|PowerShell, task 864).

A stop of a service or a database, a shutdown, reboot or suspend of a virtual machine or a host, and the removal of
access (a user, a key, a group member, a token, a firewall block) cut off whoever works with the object at that moment.
A task text written while the object stood idle does not know that a colleague switched it on five minutes ago. So
before such a command the session must say, in one line, who uses the object:

    IN-USE: <object>: enabled by <who, when>; sessions <...>; connections <...>; chat <...>

All four fields are non-empty. An honest "none" is a valid answer ("sessions none (who, last: nobody logged in)"); a
question mark, a placeholder or an empty field is not. The line may stand in the `description` of the command, in a
comment of the command (written for this call), or in the last assistant text before the call (the current turn); a
line in the text must name an object that appears in the command (any word of three or more characters of the object).
Russian field names are accepted:
включил, сессии, подключения, чат.

Which commands count is decided by action_classes.py: vm_down, svc_down, revoke. Without a valid line the command is
denied with a sample and the commands that answer the four questions. Applies to every session and every agent.

Switch: `hooks.in_use_guard` (false by default: a project that wants the rule sets it true in .claude/orchestra.json). Exceptions: `in_use.exempt` (regular expressions of the command text,
default empty). Any error - silence (fail-open).
Run: `bash "<plugin>/hooks/run.sh" in_use_guard.py` (PreToolUse Bash|PowerShell).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

GUARDED = ("vm_down", "svc_down", "revoke")
LINE_RE = re.compile(r"IN-USE:\s*(?P<obj>[^:\n]{1,160}?)\s*:\s*(?P<body>[^\n]+)", re.I)
FIELDS = (
    ("enabled by", re.compile(r"^\s*(?:enabled by|started by|switched on by|powered on by|включил\w*|поднял\w*)\s*[:\-]?\s*(.+?)\s*$", re.I)),
    ("sessions", re.compile(r"^\s*(?:sessions?|сессии|сессий)\s*[:\-]?\s*(.+?)\s*$", re.I)),
    ("connections", re.compile(r"^\s*(?:connections?|подключени\w+)\s*[:\-]?\s*(.+?)\s*$", re.I)),
    ("chat", re.compile(r"^\s*(?:chat|чат)\s*[:\-]?\s*(.+?)\s*$", re.I)),
)
PLACEHOLDER = re.compile(r"^[\s?.\-\u2013\u2014\u2026_*<>]*$|^(?:unknown|tbd|todo|n/?a|not checked|\?+|неизвестно|"
                         r"не знаю|не проверял\w*|не проверено)\W*$", re.I)
SELF_MADE = re.compile(r"systemd-run\b[^\n]*--unit|docker\s+run\b[^\n]*--name", re.I)
SAMPLE = ("IN-USE: <object>: enabled by <who, when>; sessions <who is logged in or none>; "
          "connections <clients connected now or none>; chat <what the work chat says about it or none>")
HELP = (
    "Check, then write the line: who switched it on and when (vCenter events of the VM, `systemctl status`, the uptime "
    "or the start time of the process); live sessions (`who`, `quser`, `last -n 5`); live connections (`ss -tnp`, "
    "`Get-NetTCPConnection -State Established`, for a database `select usename, client_addr, state from "
    "pg_stat_activity`); and the work chat (search the last messages for the object name). "
    "Put the line in the `description` of the command or in the text just before it.")
REASON = ("Stopping or cutting off {what} needs a named user first. No valid IN-USE line was found for it. "
          "Format: `" + SAMPLE + "`. Every field must be filled; \"none\" is an answer, \"?\" is not. " + HELP)


def parse_lines(text: str) -> list[tuple[str, dict]]:
    """All valid IN-USE lines of the text: (object, fields)."""
    out = []
    for m in LINE_RE.finditer(text or ""):
        fields: dict[str, str] = {}
        for part in re.split(r";", m.group("body")):
            for label, rx in FIELDS:
                fm = rx.match(part)
                if fm and label not in fields:
                    fields[label] = fm.group(1)
                    break
        if len(fields) == len(FIELDS) and not any(PLACEHOLDER.match(v) for v in fields.values()):
            out.append((m.group("obj").strip(), fields))
    return out


def object_in_command(obj: str, command: str) -> bool:
    low = command.lower()
    return any(tok in low for tok in re.findall(r"[\w.\-]{3,}", obj.lower()))


def last_assistant_text(data: dict, limit: int = 8) -> str:
    """Assistant text of the current turn (after the owner's last prompt), at most `limit` last messages."""
    import transcript
    path = data.get("transcript_path")
    if data.get("agent_id"):
        sub = transcript.find_subagent_transcript(data.get("agent_id"))
        path = str(sub) if sub else path
    if not path:
        return ""
    texts: list[str] = []
    for entry in transcript.iter_entries(transcript.read_tail_lines(str(path))):
        if transcript.is_prompt_boundary(entry):
            texts = []
            continue
        msg = entry.get("message") or {}
        if entry.get("type") == "assistant" and isinstance(msg.get("content"), list):
            part = "\n".join(c.get("text", "") for c in msg["content"] if isinstance(c, dict) and c.get("type") == "text")
            if part:
                texts.append(part)
    return "\n".join(texts[-limit:])


def evidence_ok(data: dict, command: str, text: str | None = None) -> bool:
    """A valid line in this very call (description, a comment of the command) counts as written for it. A line in the
    assistant text before the call must name an object that appears in the command (a line about another object does
    not cover this one)."""
    ti = data.get("tool_input") or {}
    if parse_lines(str(ti.get("description") or "")) or parse_lines(command):
        return True
    if text is None:
        try:
            text = last_assistant_text(data)
        except Exception:
            text = ""
    return any(object_in_command(o, command) for o, _ in parse_lines(text))


def decide(data: dict, cfg=None, text: str | None = None) -> dict | None:
    """-> the deny output or None. `text` replaces the transcript (the replay of journals)."""
    import action_classes
    ti = data.get("tool_input") or {}
    command = str(ti.get("command") or "")
    if data.get("tool_name") not in ("Bash", "PowerShell") or not command.strip():
        return None
    hits = [h for h in action_classes.classify(command) if h[0] in GUARDED]
    if not hits:
        return None
    if cfg is None:
        import config
        cfg = config.load()
    if SELF_MADE.search(command) and not re.search(r"\bssh\b", command):
        return None  # the same command created the object (a probe unit, a named container): nobody else uses it
    for pat in cfg.get("in_use.exempt") or []:
        try:
            if re.search(pat, command, re.I | re.S):
                return None
        except re.error:
            continue
    if evidence_ok(data, command, text):
        return None
    what = ", ".join(sorted({label for _k, label in hits}))
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": REASON.format(what=what)}}


def main() -> int:
    try:
        import config
        if not config.hook_enabled("in_use_guard"):
            return 0
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        out = decide(data)
        if out:
            sys.stdout.write(json.dumps(out, ensure_ascii=True))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
