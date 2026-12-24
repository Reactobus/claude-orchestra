#!/usr/bin/env python3
"""hands_off.py - the orchestrator does not work with its hands (PreToolUse, task 864).

The orchestrator session plans, launches and accepts; a change in a real system is the executor's job. Sessions where
this was not kept: the orchestrator took an urgent order and started to switch a virtual machine on, commit and push,
probe ports itself, while an executor worked on the same system from a stale task.

Checked only in the orchestrator session (transcript.is_orchestrator_session: the Skill `orchestrator` or an Agent with
a `LADDER:` prompt was seen) and only for the main session: a subagent call carries `agent_id` and passes. Denied:

  - git commit / push / merge / tag / cherry-pick / rebase / revert / am (any repository);
  - switching a virtual machine or a host on or off (Start-VM, Stop-VM, Restart-VM, govc vm.power, virsh, VBoxManage,
    qm, ssh <host> reboot/shutdown ...);
  - starting, stopping, restarting a service, container or database (systemctl, service, Start-Service, sc, net,
    docker, kubectl, pg_ctl ...);
  - taking access away (users, keys, firewall blocks, tokens);
  - a change in an issue tracker or a code host: a tracker MCP tool that creates / updates / deletes, curl / gh / tea /
    glab POST, PUT, PATCH, DELETE to a tracker API, gh issue|pr create|edit|close|merge|comment ...;
  - Edit / Write / MultiEdit / NotebookEdit of a file inside any git repository, and a shell write into a tracked file.

Passes: the board and the task registry (`paths.board`, `paths.task_registry`), the task folders (`paths.tasks_dir`),
the state folder (`paths.state_dir`), `output/`, the error log (`paths.errors_dir`), `hands_off.exempt_paths`, any
read, and anything matching a regular expression of `hands_off.allow` (the standing exceptions of the project: a merge
after the owner's yes, a restart of the project's own server). The reason of a refusal says: hand it to an executor.

Switch: `hooks.hands_off` (false by default: a project that wants the rule sets it true in .claude/orchestra.json).
Any error - silence (fail-open).
Run: `bash "<plugin>/hooks/run.sh" hands_off.py` (PreToolUse Bash|PowerShell|Edit|Write|MultiEdit|NotebookEdit|mcp__.*).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")
TRACKER_SERVER = re.compile(
    r"clickup|jira|linear|asana|trello|notion|youtrack|redmine|forgejo|gitea|github|gitlab|monday|shortcut|todoist|"
    r"atlassian|azure.?devops|bitbucket|plane|height|basecamp", re.I)
MUTATING_TOOL = re.compile(
    r"create|update|delete|remove|add_|_add|edit|close|reopen|move|assign|set_|_set|merge|comment|transition|archive|"
    r"push|fork|write|post|rename|label|upload|commit|submit|approve|reply|start_timer|stop_timer|track", re.I)
READ_TOOL = re.compile(r"^(get|list|search|read|find|view|fetch|query|describe|show)", re.I)
HINT = ("Hands off: this is the orchestrator session, and {what} changes a real system. Hand it to an executor: "
        "describe the task in a launch of an agent and wait for the report. Passes here: the board, the task files, "
        "output/, the error log, and any read. A standing exception of the project belongs in `hands_off.allow` "
        "(.claude/orchestra.json); the rule is switched off with `hooks.hands_off` = false.")


def _norm(p: str) -> str:
    return p.replace("\\", "/")


def _load_cfg():
    import config
    return config.load()


def _exempt_list(cfg) -> list[str]:
    keys = ("paths.board", "paths.task_registry", "paths.tasks_dir", "paths.errors_dir", "paths.state_dir")
    out = ["output", "{tmp}", "*/.claude/errors", "**/.claude/errors/**"]
    out += [str(cfg.get(k)) for k in keys if cfg.get(k)]
    out += list(cfg.get("hands_off.exempt_paths") or [])
    return out


def _edit_target(data: dict) -> str:
    ti = data.get("tool_input") or {}
    return str(ti.get("file_path") or ti.get("notebook_path") or ti.get("path") or "")


def _own_root_exempt(path: Path, root: Path, cfg) -> bool:
    """`output/` at the root of the file's own repository (a project journal) and the folders named by the settings."""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    first = rel.parts[0] if rel.parts else ""
    if first == "output":
        return True
    rels = _norm(str(rel))
    for k in ("paths.errors_dir", "paths.tasks_dir", "paths.state_dir"):
        v = _norm(str(cfg.get(k) or "")).strip("/")
        if v and (rels == v or rels.startswith(v + "/")):
            return True
    return False


def edit_hit(data: dict, cfg) -> str | None:
    import shell_repo_writes as srw
    raw = _edit_target(data)
    if not raw:
        return None
    base = data.get("cwd") or os.getcwd()
    path = Path(raw) if os.path.isabs(raw) else Path(base) / raw
    root = srw.repo_root(path)
    if root is None:
        return None
    if _own_root_exempt(path, root, cfg):
        return None
    rules = srw.exempt_rules(_exempt_list(cfg), cfg.project_dir)
    if srw.is_exempt(path, rules):
        return None
    for key in ("paths.board", "paths.task_registry"):
        v = str(cfg.get(key) or "")
        if v:
            f = Path(v) if os.path.isabs(v) else cfg.project_dir / v
            try:
                if os.path.normcase(os.path.realpath(f)) == os.path.normcase(os.path.realpath(path)):
                    return None
            except OSError:
                pass
    return f"a file edit inside the repository ({path.name})"


def shell_hit(data: dict, cfg) -> str | None:
    import action_classes
    import shell_repo_writes as srw
    command = str((data.get("tool_input") or {}).get("command") or "")
    if not command.strip():
        return None
    hits = action_classes.classify(command)
    if hits:
        return "; ".join(sorted({label for _kind, label in hits}))
    if srw.find_write(command, str(data.get("cwd") or os.getcwd()), cfg.project_dir, _exempt_list(cfg)):
        return "a shell write into a tracked file"
    return None


def mcp_hit(data: dict, cfg) -> str | None:
    tool = str(data.get("tool_name") or "")
    if not tool.startswith("mcp__"):
        return None
    parts = tool.split("__", 2)
    server, name = (parts[1], parts[2]) if len(parts) == 3 else ("", "")
    for pat in cfg.get("hands_off.tracker_tools") or []:
        if re.search(pat, tool, re.I):
            return f"the tracker tool {tool}"
    if TRACKER_SERVER.search(server) and name and not READ_TOOL.match(name) and MUTATING_TOOL.search(name):
        return f"the tracker tool {tool}"
    return None


def what_changes(data: dict, cfg) -> str | None:
    tool = str(data.get("tool_name") or "")
    if tool in EDIT_TOOLS:
        return edit_hit(data, cfg)
    if tool in SHELL_TOOLS:
        return shell_hit(data, cfg)
    return mcp_hit(data, cfg)


def allowed(data: dict, cfg) -> bool:
    """The standing exceptions: a regular expression of hands_off.allow matches the command, the file or the tool."""
    pats = cfg.get("hands_off.allow") or []
    if not pats:
        return False
    ti = data.get("tool_input") or {}
    subject = _norm(str(ti.get("command") or _edit_target(data) or data.get("tool_name") or ""))
    for pat in pats:
        try:
            if re.search(pat, subject, re.I | re.S):
                return True
        except re.error:
            continue
    return False


def is_orchestrator(data: dict) -> bool:
    import transcript
    return transcript.is_orchestrator_session(data.get("transcript_path"), data.get("session_id"))


def decide(data: dict, cfg=None, role=None) -> dict | None:
    """-> the PreToolUse deny output or None. `role` replaces the session check (the replay of journals)."""
    if data.get("agent_id"):
        return None
    cfg = cfg or _load_cfg()
    what = what_changes(data, cfg)
    if not what or allowed(data, cfg):
        return None
    if not (role if role is not None else is_orchestrator(data)):
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": HINT.format(what=what)}}


def main() -> int:
    try:
        import config
        if not config.hook_enabled("hands_off"):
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
