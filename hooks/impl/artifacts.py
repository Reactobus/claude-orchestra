#!/usr/bin/env python
"""artifacts.py - the agent's own test artifacts: a record of what it created, and its clean-up (0.10.42).

Why: test copies, probe uploads and test folders stayed after the merge, and a plain `rm -rf` needed the owner's yes.
Now the agent records every test artifact (`artifacts.sh add`), and `artifacts.sh clean --task N` removes them after
the merge. A path is removed only when it is not referenced: the project's `artifacts.reference_check` command finds no
reference to it (exit 0). Without that command nothing is removed (fail closed).

Record: `<paths.state_dir>/artifacts.jsonl`, one JSON object per line: {"path", "task", "agent", "at"}.
Writers: this module only (`artifacts.sh add` / `clean`). guard.py refuses shell writes to the file.

Accepted paths: absolute (or relative to the project), no masks, variables or `..`, inside `artifacts.roots`, not a
model file (`hooks.model_extensions`), not under `hooks.own_test_forbidden`.

Guard use (guard.py): `recursive_allowed(cmd, cfg)` lets a recursive deletion pass only when every path of the command
is a registered artifact (or inside one) and has no reference.

CLI (through `scripts/artifacts.sh`):
  add <path> --task N --agent NAME     record a test artifact
  clean --task N [--dry-run]           remove the unreferenced artifacts of the task (after the merge)
  list                                 print the record
Fail-open for the hooks, fail-closed for deletion: any error - no deletion.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import config as _config  # noqa: E402
import deletion  # noqa: E402

FILE_NAME = "artifacts.jsonl"
ABS_RE = re.compile(r"^(?:[A-Za-z]:/|/)")
GITBASH_RE = re.compile(r"^/([A-Za-z])/")
MASK_OR_VAR = re.compile(r"[*?\[\]$%`]")
CHECK_TIMEOUT = 60


def registry_file(cfg) -> Path:
    return cfg.path("paths.state_dir") / FILE_NAME


def _fold(text: str) -> str:
    return text.lower() if os.name == "nt" else text


def norm(path: str) -> str:
    """Comparison key: forward slashes, no trailing slash, Git Bash `/c/` as `c:/`, case folded on Windows."""
    p = path.strip().strip("\"'").replace("\\", "/")
    p = GITBASH_RE.sub(lambda m: m.group(1) + ":/", p)
    return _fold(p.rstrip("/"))


def absolute(cfg, path: str) -> str | None:
    """Absolute form with forward slashes; a relative path is taken from the project folder. None - refused:
    empty, a mask or variable, or `..`."""
    p = path.strip().strip("\"'")
    if not p or MASK_OR_VAR.search(p) or ".." in p.replace("\\", "/").split("/"):
        return None
    p = p.replace("\\", "/")
    if not ABS_RE.match(p):
        p = (Path(cfg.project_dir) / p).as_posix()
    p = GITBASH_RE.sub(lambda m: m.group(1) + ":/", p)
    return p.rstrip("/") or None


def roots(cfg) -> list[str]:
    out = []
    for item in cfg.get("artifacts.roots") or []:
        a = absolute(cfg, str(item))
        if a:
            out.append(norm(a))
    return out


def _inside(key: str, root: str) -> bool:
    return key == root or key.startswith(root + "/")


def refusal(cfg, path: str) -> str | None:
    """Why the path cannot be recorded or removed by this module; None - it can."""
    key = norm(path)
    exts = [e.strip().lstrip(".") for e in cfg.get("hooks.model_extensions") or [] if e and e.strip().lstrip(".")]
    if exts and re.search(r"\.(?:" + "|".join(re.escape(e) for e in exts) + r")$", key, re.I):
        return "a model file (hooks.model_extensions) is never an artifact"
    for item in cfg.get("hooks.own_test_forbidden") or []:
        forbidden = absolute(cfg, str(item))
        if forbidden and _inside(key, norm(forbidden)):
            return f"under a forbidden root ({item})"
    if not any(_inside(key, r) for r in roots(cfg)):
        return "outside artifacts.roots"
    return None


def read(cfg) -> list[dict]:
    out: list[dict] = []
    try:
        for line in registry_file(cfg).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if isinstance(rec, dict) and isinstance(rec.get("path"), str):
                    out.append(rec)
    except OSError:
        pass
    except ValueError:
        pass
    return out


def _write(cfg, rows: list[dict]) -> None:
    path = registry_file(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def covering(cfg, path: str) -> dict | None:
    """The record that holds the path (equal to it or inside it), or None."""
    key = norm(path)
    for rec in read(cfg):
        if _inside(key, norm(rec["path"])):
            return rec
    return None


def referenced(cfg, path: str) -> tuple[bool, str]:
    """(True, reason) when the path may be referenced: the check finds a reference, or cannot run (fail closed).
    The check is `artifacts.reference_check`: an argv list; `{path}` is the path as written with forward slashes,
    `{path_alt}` is the same path with backslashes doubled (the form inside JSON files), `{name}` is its last part
    (a scene names a job by that id: `"job": "<name>"`). Exit 0 - no reference."""
    template = [str(x) for x in (cfg.get("artifacts.reference_check") or [])]
    if not template:
        return True, "no artifacts.reference_check configured"
    slash = path.replace("\\", "/").rstrip("/")
    alt = slash.replace("/", "\\\\")
    name = slash.rsplit("/", 1)[-1]
    argv = [a.replace("{path_alt}", alt).replace("{name}", name).replace("{path}", slash) for a in template]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=CHECK_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return True, f"reference check failed to run: {exc}"
    if done.returncode == 0:
        return False, ""
    return True, f"reference check found a reference or failed (exit {done.returncode})"


def recursive_allowed(cmd: str, cfg) -> bool:
    """Guard: a recursive deletion of registered artifacts only. Every path the command names must be inside a record
    and unreferenced; the deletion syntax itself is checked by deletion.recursive_allowed (no variables, no chains)."""
    try:
        rows = read(cfg)
        if not rows:
            return False
        lines: list[str] = []
        for rec in rows:
            key = norm(rec["path"])
            lines += [key, key + "/"]  # the folder itself, and everything strictly inside it
        if not deletion.recursive_allowed(cmd, lines):
            return False
        named = [next(p for p in m.groups() if p) for m in deletion.PATH_RE.finditer(cmd)]
        if not named:
            return False
        for path in named:
            rec = covering(cfg, path)
            if rec is None or refusal(cfg, rec["path"]) is not None:
                return False
            if referenced(cfg, rec["path"])[0]:
                return False
        return True
    except Exception:
        return False


def cmd_add(cfg, path: str, task: str, agent: str) -> int:
    p = absolute(cfg, path)
    if p is None:
        print("artifacts: refused: the path must be absolute or relative to the project, without masks, "
              "variables or '..'", file=sys.stderr)
        return 2
    why = refusal(cfg, p)
    if why:
        print(f"artifacts: refused: {p}: {why}", file=sys.stderr)
        return 2
    rows = read(cfg)
    if any(norm(r["path"]) == norm(p) for r in rows):
        print(f"artifacts: already recorded: {p}")
        return 0
    rows.append({"path": p, "task": str(task), "agent": agent,
                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    _write(cfg, rows)
    print(f"artifacts: added: {p} (task {task}, {agent})")
    return 0


def _remove(path: str) -> None:
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    else:
        shutil.rmtree(path)


def _model_inside(cfg, path: str) -> str | None:
    """A model file inside a folder that is to be removed: the name of the first one, or None."""
    exts = [e.strip().lstrip(".") for e in cfg.get("hooks.model_extensions") or [] if e and e.strip().lstrip(".")]
    if not exts or not os.path.isdir(path):
        return None
    pat = re.compile(r"\.(?:" + "|".join(re.escape(e) for e in exts) + r")$", re.I)
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            if pat.search(name):
                return os.path.join(dirpath, name)
    return None


def cmd_clean(cfg, task: str, dry_run: bool) -> int:
    rows = read(cfg)
    mine = [r for r in rows if str(r.get("task")) == str(task)]
    if not mine:
        print(f"artifacts: no artifacts of task {task}")
        return 0
    if not cfg.get("artifacts.reference_check"):
        print("artifacts: artifacts.reference_check is not set in .claude/orchestra.json: nothing is removed",
              file=sys.stderr)
        return 2
    kept = [r for r in rows if str(r.get("task")) != str(task)]
    removed = 0
    for rec in mine:
        path = rec["path"]
        if not os.path.lexists(path):
            print(f"artifacts: gone: {path}")
            continue  # the record is dropped: nothing to remove
        why = refusal(cfg, path) or _model_inside(cfg, path)
        if why:
            print(f"artifacts: kept: {path}: {why}")
            kept.append(rec)
            continue
        ref, reason = referenced(cfg, path)
        if ref:
            print(f"artifacts: kept: {path}: {reason}")
            kept.append(rec)
            continue
        if dry_run:
            print(f"artifacts: would remove: {path}")
            kept.append(rec)
            continue
        _remove(path)
        removed += 1
        print(f"artifacts: removed: {path}")
    if not dry_run:
        _write(cfg, kept)
    print(f"artifacts: task {task}: removed {removed} of {len(mine)}")
    return 0


def cmd_list(cfg) -> int:
    rows = read(cfg)
    if not rows:
        print("artifacts: the record is empty")
    for rec in rows:
        print(f"{rec.get('task', '?')}\t{rec.get('agent', '?')}\t{rec['path']}\t{rec.get('at', '')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="artifacts.sh", description="Record and clean the agent's test artifacts.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="record a test artifact")
    add.add_argument("path")
    add.add_argument("--task", required=True)
    add.add_argument("--agent", default="agent")
    clean = sub.add_parser("clean", help="remove the unreferenced artifacts of a task")
    clean.add_argument("--task", required=True)
    clean.add_argument("--dry-run", action="store_true")
    sub.add_parser("list", help="print the record")
    args = parser.parse_args(argv)
    cfg = _config.load()
    if args.cmd == "add":
        return cmd_add(cfg, args.path, args.task, args.agent)
    if args.cmd == "clean":
        return cmd_clean(cfg, args.task, args.dry_run)
    return cmd_list(cfg)


if __name__ == "__main__":
    sys.exit(main())
