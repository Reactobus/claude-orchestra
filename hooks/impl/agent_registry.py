#!/usr/bin/env python3
"""agent_registry.py - the registry of model files the agent itself created (agent-created.jsonl, 0.10.31).

Why: a plain `rm` of an own test model used to need a line in own-test-files.txt, which the owner edits by hand, or
a fresh yes in chat with the path named. Now the hook records what the agent created, and the guard allows a plain
deletion of exactly those paths without a question. Everything not in the registry stays read-only from shell.

Writers: this hook only. The model cannot add a line: guard.py refuses shell writes to the file and class_start_guard.py
asks on Write/Edit of it (a removal of lines is allowed, an added line is not).

Hook: PostToolUse for Write (a new file) and for Bash / PowerShell (the upload answer of the local server and the
pruning of entries whose file is gone).
- Write: the tool result must be `type: "create"` (an overwrite is not recorded), the path has a model extension
  (hooks.model_extensions), the file exists now and was created at most RECENT_SECONDS ago.
- Bash / PowerShell: one plain curl upload (-F, --form, -T, --upload-file, --data-binary @file) to 127.0.0.1,
  localhost or [::1] under /api/, with no chain, pipe, echo or substitution; its JSON answer with `saved` or `path`
  (absolute, with a model extension, existing and recently created) is recorded. Every Bash / PowerShell result also
  prunes the entries whose file is gone.
- Each entry: {"path": "<as the tool wrote it>", "by": "Write" | "server", "at": "<ISO time>"}.

Fail-open: any error - silence. Nothing is raised to the hook runner.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import deletion  # noqa: E402  (recursive_own_folder: a recorded folder is deleted by its exact path)

REGISTRY_NAME = "agent-created.jsonl"
RECENT_SECONDS = 600  # a file counts as created by the agent only when it is at most this old at the hook
# Only one plain curl upload to a local server: no chains, pipes, echo/printf, substitutions or redirections.
SINGLE_CURL = re.compile(r"^\s*curl\s[^;|&`$<>\n\r]*$", re.I)
LOCAL_API = re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/api/", re.I)
UPLOAD_FLAG = re.compile(r"(?:^|\s)(?:-F|--form|--form=\S*|-T|--upload-file|--data-binary\s*=?\s*@)\S*", re.I)
JSON_FIELD = re.compile(r'"(saved|path)"\s*:\s*"((?:[^"\\]|\\.)+)"')


def registry_file(cfg) -> Path:
    return cfg.path("paths.state_dir") / REGISTRY_NAME


def _model_ext(cfg) -> re.Pattern | None:
    exts = [e.strip().lstrip(".") for e in cfg.get("hooks.model_extensions") if e and e.strip().lstrip(".")]
    if not exts:
        return None
    return re.compile(r"\.(?:" + "|".join(re.escape(e) for e in exts) + r")$", re.I)


def _norm(path: str) -> str:
    """Lower-case, forward slashes, no trailing slash: the form zones and registry lines are compared in."""
    return str(path).strip().strip("\"'").replace("\\", "/").rstrip("/").lower()


def zone_roots(cfg) -> list[str]:
    """hooks.own_test_zones (project setting, 0.10.48): folders where the agent's new files count as its own."""
    out = []
    for z in cfg.get("hooks.own_test_zones") or []:
        norm = _norm(str(z))
        if norm and ".." not in norm.split("/") and "*" not in norm and "?" not in norm:
            out.append(norm)
    return out


def _in_zone(cfg, path: str) -> bool:
    """The path is strictly inside one of the zones (not the zone folder itself, no `..`, no masks)."""
    norm = _norm(path)
    if not norm or ".." in norm.split("/") or any(c in norm for c in "*?$%`<>|"):
        return False
    return any(norm.startswith(root + "/") for root in zone_roots(cfg))


def own_ext_re(cfg) -> re.Pattern | None:
    """hooks.own_test_extensions (0.10.48): extensions of files the agent may create in a zone."""
    exts = [e.strip().lstrip(".") for e in (cfg.get("hooks.own_test_extensions") or []) if e and e.strip().lstrip(".")]
    if not exts:
        return None
    return re.compile(r"\.(?:" + "|".join(re.escape(e) for e in exts) + r")$", re.I)


def own_ext_list(cfg) -> list[str]:
    return [e.strip().lstrip(".") for e in (cfg.get("hooks.own_test_extensions") or []) if e and e.strip().lstrip(".")]


def own_zone_file(cfg, path: str) -> bool:
    """A file in a zone with one of the own extensions: the agent may record it when it creates it."""
    ext = own_ext_re(cfg)
    return bool(ext and ext.search(path) and _in_zone(cfg, path))


def read_entries(cfg) -> list[dict]:
    out: list[dict] = []
    try:
        for line in registry_file(cfg).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if isinstance(rec, dict) and isinstance(rec.get("path"), str):
                out.append(rec)
    except Exception:
        pass
    return out


def read_paths(cfg) -> list[str]:
    """Paths of the registry, as lines for deletion.own_test_allowed (plain strings)."""
    return [str(rec["path"]) for rec in read_entries(cfg)]


def _write(cfg, entries: list[dict]) -> None:
    path = registry_file(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)
    path.write_text(body, encoding="utf-8")


def _created_at(path: str) -> float | None:
    """Creation time: st_ctime on Windows, st_birthtime where the system has it, else st_mtime. None - no file."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if os.name == "nt":
        return st.st_ctime
    return getattr(st, "st_birthtime", None) or st.st_mtime


def is_recent(path: str, now: float | None = None) -> bool:
    """The file exists and was created at most RECENT_SECONDS before now (an old file is the owner's, not the agent's)."""
    created = _created_at(path)
    if created is None:
        return False
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    return now - created <= RECENT_SECONDS


def is_single_upload(cmd: str) -> bool:
    """One curl command, to a local server under /api/, that uploads a file (-F, --form, -T, --upload-file,
    --data-binary @file). A GET or a chain with echo/printf is not an upload and records nothing."""
    if not SINGLE_CURL.match(cmd or ""):
        return False
    return bool(LOCAL_API.search(cmd)) and bool(UPLOAD_FLAG.search(cmd))


def record(cfg, path: str, by: str, need_recent: bool = True) -> bool:
    """Adds an existing model file, or an own-extension file inside a zone, that the agent made. True when a line was
    added. need_recent: the file was created at most RECENT_SECONDS ago (Write, server upload); Blender passes False
    because the caller compares the files with the state before the call (blender_registry.py)."""
    if not path or not os.path.isfile(path):
        return False
    ext = _model_ext(cfg)
    is_model = bool(ext and ext.search(path))
    if not is_model and not own_zone_file(cfg, path):
        return False
    if need_recent and not is_recent(path):
        return False
    entries = read_entries(cfg)
    if any(_same(e["path"], path) for e in entries):
        return False
    entries.append({"path": path, "by": by, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    _write(cfg, entries)
    return True


def record_folder(cfg, path: str, by: str) -> bool:
    """Adds a folder the agent created (a `dir` entry). Only a folder strictly inside a zone. True when a line was added."""
    if not path or not os.path.isdir(path) or not _in_zone(cfg, path):
        return False
    entries = read_entries(cfg)
    if any(_same(e["path"], path) for e in entries):
        return False
    entries.append({"path": path, "by": by, "dir": True, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    _write(cfg, entries)
    return True


def folder_allowed(cfg, folder: str) -> bool:
    """A recorded folder whose every file is a recorded file of the agent: a recursive delete of it needs no yes.
    A file the owner put there later is not in the registry, so the folder is not allowed (fail closed)."""
    entries = read_entries(cfg)
    if not any(e.get("dir") and _same(e["path"], folder) for e in entries):
        return False
    files = {_norm(e["path"]) for e in entries if not e.get("dir")}
    try:
        for dirpath, _dirs, names in os.walk(folder):
            for name in names:
                if _norm(os.path.join(dirpath, name)) not in files:
                    return False
    except OSError:
        return False
    return True


def own_folder_lines(cfg) -> list[str]:
    """Folders of the registry whose contents are all the agent's files, as exact paths for deletion.recursive_allowed."""
    return [str(e["path"]) for e in read_entries(cfg) if e.get("dir") and folder_allowed(cfg, str(e["path"]))]


def recursive_own_folder(cmd: str, cfg) -> bool:
    """A recursive delete (rm -rf, Remove-Item -Recurse) of exactly one folder the agent created, nothing else in it."""
    lines = own_folder_lines(cfg)
    return bool(lines) and deletion.recursive_allowed(cmd, lines)


def prune(cfg) -> int:
    """Drops the entries whose file is gone (deleted by the agent's own rm). Returns the number dropped."""
    entries = read_entries(cfg)
    alive = [e for e in entries if os.path.exists(e["path"])]
    if len(alive) != len(entries):
        _write(cfg, alive)
    return len(entries) - len(alive)


def _same(a: str, b: str) -> bool:
    def key(p: str) -> str:
        return str(p).replace("\\", "/").rstrip("/").lower()
    return key(a) == key(b)


def server_paths(stdout: str) -> list[str]:
    """Values of `saved` / `path` in the JSON answer of the local server (escapes decoded)."""
    out: list[str] = []
    for _key, raw in JSON_FIELD.findall(stdout or ""):
        try:
            value = json.loads('"' + raw + '"')
        except Exception:
            continue
        if os.path.isabs(value) or re.match(r"^[A-Za-z]:[\\/]", value):
            out.append(value)
    return out


def _output_text(resp) -> str:
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        return "\n".join(str(resp.get(k) or "") for k in ("stdout", "output", "text"))
    return ""


def handle(data: dict, cfg) -> list[str]:
    """Records/prunes for one PostToolUse payload; returns the paths recorded (for tests)."""
    tool = data.get("tool_name")
    tin = data.get("tool_input") or {}
    resp = data.get("tool_response")
    added: list[str] = []
    if tool == "Write":
        kind = resp.get("type") if isinstance(resp, dict) else None
        path = str(tin.get("file_path") or "")
        if kind == "create" and record(cfg, path, "Write"):
            added.append(path)
            # 0.10.48: the folders the Write created (inside a zone, created at most RECENT_SECONDS ago) are the agent's
            parent = os.path.dirname(path)
            top = None
            while parent and _in_zone(cfg, parent) and _created_at(parent) is not None and is_recent(parent):
                top = parent
                parent = os.path.dirname(parent)
            if top:
                record_folder(cfg, top, "Write")
    elif tool in ("Bash", "PowerShell"):
        cmd = str(tin.get("command") or "")
        if is_single_upload(cmd):
            for path in server_paths(_output_text(resp)):
                if record(cfg, path, "server"):
                    added.append(path)
        prune(cfg)
    return added


def main() -> None:
    try:
        import config
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        handle(data, config.load())
    except Exception:
        return  # fail-open


if __name__ == "__main__":
    main()
