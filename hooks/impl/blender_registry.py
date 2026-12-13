#!/usr/bin/env python3
"""blender_registry.py - files and folders the agent creates through the Blender MCP (0.10.48).

Why: Write records what the agent created (agent_registry.py). A Blender script run through
`mcp__blender__execute_blender_code` creates files inside Blender, so no Write event shows them. This hook takes the same
evidence another way: before the call it notes which paths named in the code (in quotes, inside a zone of
hooks.own_test_zones, with an own extension or a model extension) do not exist yet; after the call the paths that now
exist are recorded in the same registry (agent-created.jsonl) with by = "blender". Folders that were missing before are
recorded as folders when they now exist.

Modes (argv): `pre` - PreToolUse, `post` - PostToolUse. The pending state lives in <state_dir>/blender-pending/<id>.json,
keyed by tool_use_id; without that id nothing is recorded (fail closed). A file that existed before the call is never
recorded: its name was in the code, but it is the owner's.

Fail-open: any error - silence. Nothing is raised to the hook runner.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TOOL = "mcp__blender__execute_blender_code"
QUOTED = re.compile(r"""(["'])((?:(?!\1).){1,400})\1""")
ID_OK = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")


def _candidates(code: str, cfg) -> tuple[list[str], list[str]]:
    """Paths in the code that are inside a zone: (files, missing folders strictly inside a zone)."""
    import agent_registry
    own = agent_registry.own_ext_re(cfg)
    model = agent_registry._model_ext(cfg)
    files: list[str] = []
    dirs: list[str] = []
    for _q, text in QUOTED.findall(code or ""):
        raw = text.strip()
        if not agent_registry._in_zone(cfg, raw) or "*" in raw or "?" in raw:
            continue
        is_file = bool((own and own.search(raw)) or (model and model.search(raw)))
        if is_file and not os.path.exists(raw):
            files.append(raw)
        parent = os.path.dirname(raw)
        while parent and agent_registry._in_zone(cfg, parent) and not os.path.exists(parent):
            dirs.append(parent)
            parent = os.path.dirname(parent)
    return sorted(set(files)), sorted(set(dirs))


def _pending_file(cfg, tool_use_id: str) -> Path:
    return cfg.path("paths.state_dir") / "blender-pending" / f"{tool_use_id}.json"


def pre(data: dict, cfg) -> bool:
    tid = str(data.get("tool_use_id") or "")
    code = str((data.get("tool_input") or {}).get("code") or "")
    if not ID_OK.match(tid) or not code:
        return False
    files, dirs = _candidates(code, cfg)
    if not files and not dirs:
        return False
    path = _pending_file(cfg, tid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"files": files, "dirs": dirs}, ensure_ascii=False), encoding="utf-8")
    return True


def post(data: dict, cfg) -> list[str]:
    import agent_registry
    tid = str(data.get("tool_use_id") or "")
    if not ID_OK.match(tid):
        return []
    path = _pending_file(cfg, tid)
    if not path.is_file():
        return []
    try:
        pending = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pending = {}
    try:
        path.unlink()
    except OSError:
        pass
    added: list[str] = []
    for item in pending.get("files") or []:
        if agent_registry.record(cfg, str(item), "blender", need_recent=False):
            added.append(str(item))
    for item in pending.get("dirs") or []:
        if agent_registry.record_folder(cfg, str(item), "blender"):
            added.append(str(item))
    return added


def main() -> None:
    try:
        import config
        mode = sys.argv[1] if len(sys.argv) > 1 else ""
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        if data.get("tool_name") != TOOL:
            return
        cfg = config.load()
        if mode == "pre":
            pre(data, cfg)
        elif mode == "post":
            post(data, cfg)
    except Exception:
        return  # fail-open


if __name__ == "__main__":
    main()
