#!/usr/bin/env python
"""Stop hook: the agent asks the owner about deleting its own test artifacts (0.10.42).

The failure it stops: the owner has said many times that the agent deletes its own test files itself. The last reply
asks "delete?" about a path that the agent recorded (artifacts.jsonl, `artifacts.sh add`) or about a folder under
`artifacts.test_roots`. Then the Stop is blocked once per turn: the path is cleaned with `artifacts.sh clean`, no question.

A reply line counts when it has a deletion word (delete, remove, rm, the Russian "удал..." stem) and a question mark
(or "yes to delete"), and it names an artifact or a test root (case and slashes ignored). Fenced code is skipped.
A path outside the record is the owner's: it is not blocked here (a deletion needs the owner's yes elsewhere).
Switch: `hooks.artifact_question` (true). Any error - silence (fail-open).
Run: `bash "<plugin>/hooks/run.sh" artifact_question.py` (Stop).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import artifacts as _artifacts  # noqa: E402
import config as _config  # noqa: E402
import deferral_guard as _deferral  # noqa: E402  (the last assistant text of the transcript)
from config import stop_block_mark, stop_loop_skip  # noqa: E402

NAME = "artifact_question.py"
DELETE_WORD = re.compile(r"удал|стер|delet|remov|\brm\b", re.I)
QUESTION = re.compile(r"\?|yes to delete|да на удален", re.I)
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def _key(text: str) -> str:
    return text.replace("\\", "/").lower()


def offending_lines(text: str, targets: list[str]) -> list[str]:
    """Reply lines that ask about deleting a target (an artifact path or a test root)."""
    keys = [_key(t).rstrip("/") for t in targets if t.strip()]
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.strip():
            continue
        if not (DELETE_WORD.search(line) and QUESTION.search(line)):
            continue
        low = _key(line)
        if any(k and k in low for k in keys):
            out.append(line.strip()[:200])
    return out


def targets(cfg) -> list[str]:
    names = [rec["path"] for rec in _artifacts.read(cfg)]
    names += [str(x) for x in (cfg.get("artifacts.test_roots") or []) if str(x).strip()]
    return names


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        if stop_loop_skip(NAME, data):
            return
        cfg = _config.load()
        if not cfg.get("hooks.artifact_question"):
            return
        text = str(data.get("last_assistant_message") or "") or _deferral._last_text(str(data.get("transcript_path") or ""))
        bad = offending_lines(text, targets(cfg))
        if not bad:
            return
        stop_block_mark(NAME, data)
        sys.stdout.write(json.dumps({"decision": "block", "reason": (
            "Your own test artifacts are deleted by you, without asking. Asked about: " + " | ".join(bad) + ". "
            "Remove them with `artifacts.sh clean --task N` (only the unreferenced ones; the rest stay), "
            "then report the line \"removed: ...\". Do not ask the owner about your own test files.")}))
    except Exception:
        return


if __name__ == "__main__":
    main()
