#!/usr/bin/env python3
"""replay_hands_off.py - run hands_off.py and in_use_guard.py over past session journals (the replay of a new rule).

Usage: python replay_hands_off.py --out <hits.jsonl> [--root <projects dir> ...] [--workers 3] [--allow <regex> ...]

Every tool call of every journal under the root (default `~/.claude/projects`: `<project>/<session>.jsonl` and
`<project>/<session>/subagents/*.jsonl`) goes through both mechanisms:

  - hands_off: the role is rebuilt like the hook does it: a main-session journal becomes "orchestrator" from the first
    Skill call named `orchestrator` or the first Agent call whose prompt starts with `LADDER:`; a subagent journal is
    never the orchestrator. The project settings are the defaults with `hooks.hands_off` on.
  - in_use_guard: a guarded command (stop, shutdown, access removal) without a valid IN-USE line in its description,
    its text or the assistant text of the turn counts as a hit.

Paths of worktrees that no longer exist are placed in a repository by a name rule (`<...>/GitHub/<name>/...`), because
the hook asks the file system. Nothing is executed; the journals are only read. The output is one JSON line per hit
and a summary on stdout. The journals are private: the output stays out of any repository.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from multiprocessing import Pool
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "hooks" / "impl"))

GUARDED = ("vm_down", "svc_down", "revoke")


def _setup(allow: list[str]):
    import config
    import shell_repo_writes as srw
    values = dict(config.DEFAULTS)
    values["hooks.hands_off"] = True
    values["hands_off.allow"] = list(allow)
    project = Path(os.environ.get("REPLAY_PROJECT_DIR") or Path.cwd())
    cfg = config.Config(project, values, "replay")
    orig = srw.repo_root

    def repo_root(path):
        real = orig(path)
        if real is not None:
            return real
        parts = path.parts
        for i, p in enumerate(parts):
            if p.lower() == "github" and len(parts) > i + 2:
                return Path(*parts[:i + 2])
        return None

    srw.repo_root = repo_root  # `tracked` keeps the real check: a file that no longer exists counts as untracked
    return cfg


def _blocks(entry: dict):
    msg = entry.get("message") or {}
    content = msg.get("content")
    if entry.get("type") == "assistant" and isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                yield b


def _is_boundary(entry: dict) -> bool:
    import transcript
    return transcript.is_prompt_boundary(entry)


def process_file(args):
    path, allow = args
    import action_classes
    import hands_off
    import in_use_guard
    cfg = _setup(allow)
    is_sub = "subagents" in Path(path).parts
    agent_id = Path(path).stem if is_sub else None
    parts = Path(path).parts
    session = parts[parts.index("subagents") - 1] if is_sub else Path(path).stem
    orch = False
    calls = 0
    hits: list[dict] = []
    texts: list[str] = []
    counts = {"hands_off": 0, "in_use": 0, "orchestrator_calls": 0}
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError:
        return 0, counts, hits
    with fh:
        for line in fh:
            if '"tool_result"' in line:  # results are the bulk of a journal and carry no call
                continue
            if '"role":"assistant"' not in line and '"type":"user"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == "user":
                if _is_boundary(entry):
                    texts = []
                continue
            if entry.get("isSidechain") and not is_sub:
                continue
            for b in _blocks(entry):
                if b.get("type") == "text":
                    texts.append(str(b.get("text") or ""))
                    texts = texts[-8:]
                    continue
                if b.get("type") != "tool_use":
                    continue
                calls += 1
                name = str(b.get("name") or "")
                inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                if not is_sub and (
                        (name == "Skill" and "orchestrator" in str(inp.get("skill") or "").lower()) or
                        (name == "Agent" and str(inp.get("prompt") or "").lstrip().startswith("LADDER:"))):
                    orch = True
                if orch:
                    counts["orchestrator_calls"] += 1
                data = {"tool_name": name, "tool_input": inp, "cwd": entry.get("cwd") or str(cfg.project_dir)}
                if agent_id:
                    data["agent_id"] = agent_id
                who = "agent" if is_sub else ("orchestrator" if orch else "main")
                row = {"session": session, "ts": entry.get("timestamp"), "tool": name, "who": who,
                       "file": str(path), "subject": str(inp.get("command") or inp.get("file_path")
                                                          or inp.get("notebook_path") or name)[:300].replace("\n", " ")}
                out = hands_off.decide(data, cfg, role=orch)
                if out:
                    counts["hands_off"] += 1
                    found = action_classes.classify(str(inp.get("command") or ""))
                    hits.append(dict(row, mech="hands_off", reason=out["hookSpecificOutput"]["permissionDecisionReason"][:60],
                                     kinds=[k for k, _ in found], labels=[lb for _, lb in found],
                                     command=str(inp.get("command") or "")))
                if name in ("Bash", "PowerShell") and inp.get("command"):
                    gh = [h for h in action_classes.classify(str(inp["command"])) if h[0] in GUARDED]
                    if gh:
                        res = in_use_guard.decide(data, cfg, "\n".join(texts))
                        if res:
                            counts["in_use"] += 1
                            hits.append(dict(row, mech="in_use", reason="; ".join(sorted({lb for _k, lb in gh})),
                                             kinds=sorted({k for k, _ in gh}), labels=sorted({lb for _, lb in gh}),
                                             command=str(inp["command"])))
    return calls, counts, hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", action="append", default=[])
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--allow", action="append", default=[])
    ns = ap.parse_args()
    roots = [Path(r) for r in ns.root] or [Path.home() / ".claude" / "projects"]
    files = []
    for root in roots:
        files += [str(p) for p in root.glob("*/*.jsonl")] + [str(p) for p in root.glob("*/*/subagents/**/*.jsonl")]
    total_calls, total = 0, {"hands_off": 0, "in_use": 0, "orchestrator_calls": 0}
    n_hits = 0
    with open(ns.out, "w", encoding="utf-8") as out, Pool(max(1, ns.workers)) as pool:
        for calls, counts, hits in pool.imap_unordered(process_file, [(f, ns.allow) for f in files], chunksize=4):
            total_calls += calls
            for k in total:
                total[k] += counts[k]
            for h in hits:
                out.write(json.dumps(h, ensure_ascii=False) + "\n")
                n_hits += 1
    print(json.dumps({"files": len(files), "calls": total_calls, **total, "hits": n_hits}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
