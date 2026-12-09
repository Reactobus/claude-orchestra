#!/usr/bin/env python3
"""owner_approval.py - evidence that the owner approved an action in chat.

The `# owner-approved` marker is written by the model, so on its own it proves nothing. It lifts a ban only when the
session transcript shows all of the following:
  a) the owner's last prompt is a real human prompt (origin kind "human", not a summary, a notification, a command
     or a message of another session), at most `guard.owner_approval_minutes` old, with an approval word from
     `guard.owner_approval_words` (whole word, any letter case) and without a negation (no, not, don't, ...);
  b) every path the action names is the same path as a token of one of two texts: the owner's prompt, or the
     assistant message just before it when that message asks about deleting or overwriting the path (a line with a
     deletion verb and a question mark). The questions file is not a source: the model writes it.
Paths compare exactly after normalization (slashes, drive letter, case on Windows, trailing slash). Parent folders,
`.`, `..`, `~`, masks, variables, drive roots and shell globs are never approved.
Any missing piece - no approval. Errors - no approval (fail-closed for the evidence; the callers keep their bans).

Used by guard.py (model files, recursive deletion, the own-test registry), guard_decision.py (ask decisions) and
class_start_guard.py (Edit of the own-test registry). The marker is never needed for an Edit: only the evidence counts.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import transcript  # noqa: E402  (owner prompts, transcript tail)

# A path-like word of a command: with a slash or backslash, or a file name with an extension.
PATH_WORD = re.compile(r"[^\s\"'`;|&<>()=]*[/\\][^\s\"'`;|&<>()=]+|[^\s\"'`;|&<>()=/\\]+\.[A-Za-z0-9]{1,5}(?![\w/\\])")
IGNORED_PATHS = ("/dev/", "nul", "&1", "&2")
NEGATION = re.compile(r"(?<!\w)(?:не|нет|no|not|never|нельзя)(?!\w)|don'?t|don’t", re.I)
DELETE_VERB = re.compile(r"удал|стер|перезап|delete|remov|overwrit|erase|wipe", re.I)
# a path inside a text: the characters around it end a token (start, space, quote, bracket, punctuation)
LEFT_EDGE = r"(?:^|(?<=[\s\"'`(\[{<>=,;:«„“]))"
RIGHT_EDGE = r"/?(?=$|[\s\"'`)\]}<>,;:?!»”“]|\.(?:\s|$))"
FORBIDDEN_CHARS = set("*?$`[]{}")


def _text(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text") or "") for c in content
                         if isinstance(c, dict) and c.get("type") == "text")
    return ""


def _epoch(ts) -> float | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _words(cfg) -> list[str]:
    return [str(w).strip() for w in (cfg.get("guard.owner_approval_words") or []) if str(w).strip()]


def _normalize(text: str) -> str:
    """Comparable form of a path or of a text: slashes, drive letter `C:` for `/c/`, case on Windows."""
    t = str(text).strip().strip("\"'`").replace("\\", "/")
    t = re.sub(r"(?<![\w:])/([A-Za-z])/", r"\1:/", t)
    t = re.sub(r"(?<![\w])([A-Za-z]):(?=/)", lambda m: m.group(1).lower() + ":", t)  # drive letter, anywhere in a text
    if os.name == "nt":
        t = t.lower()
    return t


def _approved_path(path: str) -> str | None:
    """Normalized path when it may be approved at all; None for parent folders, `.`, `~`, masks, variables and roots."""
    p = _normalize(path)
    if not p or any(ch in FORBIDDEN_CHARS for ch in p) or p.startswith("~"):
        return None
    if re.fullmatch(r"[A-Za-z]:/?|/", p):
        return None
    if any(seg in (".", "..") for seg in p.split("/")):
        return None
    return p.rstrip("/") or None


def _named(path: str, texts: list[str]) -> bool:
    """True when the normalized path is a whole token of one of the texts (no longer path continues it)."""
    p = _approved_path(path)
    if p is None:
        return False
    pattern = re.compile(LEFT_EDGE + re.escape(p) + RIGHT_EDGE, re.M)
    return any(pattern.search(_normalize(t)) for t in texts if t)


QUOTED = re.compile(r"«[^»]*»|\"[^\"]*\"|`[^`]*`")
QUOTE_LINE = re.compile(r"^[ \t]*>.*$", re.M)


def _bare(text: str) -> str:
    """The owner's own words: quoted parts (`> ` lines, «...», "...", `...`) left out. The approval word and the
    negation are read from these words only: a quoted assistant sentence like «файл не удалён» is not the owner's
    no, and a quote in front of `да удали` does not push the approval word out of the head of the reply."""
    return QUOTED.sub(" ", QUOTE_LINE.sub(" ", text))


def _negated(text: str) -> bool:
    return NEGATION.search(text) is not None


def _question_lines(text: str) -> str:
    """Lines of the assistant message that ask about deleting or overwriting something (a question mark on the line)."""
    return "\n".join(line for line in text.splitlines() if "?" in line and DELETE_VERB.search(line))


APPROVAL_HEAD = 60  # the approval word starts its line; the head checked is the line's first characters
PATH_ABOVE = 3  # the paths of the approval may stand in the approval line or in this many non-empty lines above it


FORBID = re.compile(r"(?<!\w)(?:не трогай|не удаляй|не стирай|оставь|сохрани|keep|don'?t delete|do not delete"
                    r"|don'?t touch|do not touch)(?!\w)", re.I)


def _forbids_path(line: str) -> bool:
    """A line with a prohibition of deletion or touch (the list in FORBID) and a path in it. Such a line is never a
    source of approval above the yes line; a plain negation ("не нужен") does not count."""
    return FORBID.search(line) is not None and PATH_WORD.search(line) is not None


def _approval_window(owner: str, words: list[str]) -> str | None:
    """Text for the path check: the approval line and up to PATH_ABOVE non-empty lines directly above it. The approval
    word stands in the first APPROVAL_HEAD characters of a line, and that line has no negation (quoted parts left
    out). A pasted block above the approval line may hold paths and any words. None - no such line."""
    lines = owner.splitlines()
    for i, line in enumerate(lines):
        bare = _bare(line)
        if not bare.strip():
            continue
        head = bare.strip()[:APPROVAL_HEAD]
        if not any(re.match(re.escape(w) + r"(?!\w)", head, re.I) for w in words):
            continue  # the approval word starts the line (a yes inside a later clause is no yes)
        if _negated(bare):
            continue
        if PATH_WORD.search(line):
            return line  # the approval line names its own paths: only they are approved, not the lines above
        above = [ln for ln in lines[:i] if ln.strip() and not _forbids_path(ln)][-PATH_ABOVE:]
        return "\n".join(above + [line])
    return None
SHORT_REPLY = 200  # a longer reply approves only the paths it names itself (not the assistant's question)


def _key(entry: dict) -> str:
    """Identity of the owner's reply, to spend its approval once."""
    return str(entry.get("uuid") or hashlib.sha1((str(entry.get("timestamp")) + _text(entry)).encode("utf-8"))
               .hexdigest())


def _used_path() -> Path:
    import config
    return config.state_dir() / "owner-approval-used.json"


def _used_keys() -> list[str]:
    try:
        return [str(k) for k in json.loads(_used_path().read_text(encoding="utf-8"))]
    except Exception:
        return []


def evidence(payload: dict | None, cfg, now: float | None = None) -> dict | None:
    """{'owner', 'assistant', 'assistant_full', 'short', 'key'} when the owner's recent approval is in the transcript;
    None when it is not (no transcript, no recent owner prompt, no approval word at its start, a negation)."""
    try:
        path = str((payload or {}).get("transcript_path") or "")
        if not path or not os.path.isfile(path):
            return None
        entries = list(transcript.iter_entries(transcript.read_tail_lines(path)))
        idx = None
        for i in range(len(entries) - 1, -1, -1):
            if transcript.is_owner_prompt(entries[i]):
                idx = i
                break
        if idx is None:
            return None
        owner = _text(entries[idx])
        ts = _epoch(entries[idx].get("timestamp"))
        now = time.time() if now is None else now
        if ts is None or now - ts > float(cfg.get("guard.owner_approval_minutes")) * 60 or now - ts < -60:
            return None
        window = _approval_window(owner, _words(cfg))
        if window is None:
            return None
        full = ""
        for e in reversed(entries[:idx]):
            if e.get("type") == "assistant" and not e.get("isSidechain") and _text(e).strip():
                full = _text(e)
                break
        return {"owner": owner, "window": window, "assistant": _question_lines(full),
                "assistant_full": full if "?" in full else "",
                "short": len(owner.strip()) <= SHORT_REPLY, "key": _key(entries[idx])}
    except Exception:
        return None


def approved(payload: dict | None, cfg, paths: list[str], now: float | None = None,
             command: str | None = None) -> bool:
    """True when the owner's recent approval exists, is not spent yet, and names every path (see the module doc).
    A reply longer than SHORT_REPLY names paths only by itself. No paths: the command text itself must be in the
    assistant's question just before the yes (a yes to another question approves nothing)."""
    ev = evidence(payload, cfg, now)
    if ev is None or ev["key"] in _used_keys():
        return False
    if not paths:
        return _command_asked(command, ev)
    texts = [ev["window"], ev["assistant"]] if ev["short"] else [ev["window"]]
    return all(_named(str(p), texts) for p in paths)


ASK_TOOL = "AskUserQuestion"
ANSWER_PAIR = re.compile(r'"[^"\n]*"\s*=\s*"([^"\n]*)"')  # `"<question>"="<answer>"` in the tool result text


def _blocks(entry: dict) -> list[dict]:
    content = (entry.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _result_text(block: dict, entry: dict) -> tuple[str, list[str]]:
    """(full text of an AskUserQuestion tool result, the answer strings in it)."""
    content = block.get("content")
    if isinstance(content, list):
        content = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
    text = str(content or "")
    answers = ANSWER_PAIR.findall(text)
    tur = entry.get("toolUseResult")
    if isinstance(tur, dict) and isinstance(tur.get("answers"), dict):
        answers += [str(v) for v in tur["answers"].values()]
        text += "\n" + "\n".join(f"{k}={v}" for k, v in tur["answers"].items())
    return text, answers


def _yes(answer: str, words: list[str]) -> bool:
    bare = _bare(answer)
    head = bare.strip()[:APPROVAL_HEAD]
    return any(re.match(re.escape(w) + r"(?!\w)", head, re.I) for w in words) and not _negated(bare)


def answer_evidence(payload: dict | None, cfg, now: float | None = None) -> dict | None:
    """{'text', 'key'} when the newest AskUserQuestion answer after the owner's last prompt is a yes: an approval word
    starts an answer and that answer has no negation. `text` is the whole tool result, the question included, so the
    objects the dialog names count as named. None - no such answer, too old, or an error (fail-closed)."""
    try:
        path = str((payload or {}).get("transcript_path") or "")
        if not path or not os.path.isfile(path):
            return None
        entries = list(transcript.iter_entries(transcript.read_tail_lines(path)))
        last_owner = -1
        for i, entry in enumerate(entries):
            if transcript.is_owner_prompt(entry):
                last_owner = i
        asked = {b.get("id") for e in entries for b in _blocks(e)
                 if b.get("type") == "tool_use" and b.get("name") == ASK_TOOL}
        now = time.time() if now is None else now
        for i in range(len(entries) - 1, last_owner, -1):
            entry = entries[i]
            for block in _blocks(entry):
                if block.get("type") != "tool_result" or block.get("tool_use_id") not in asked:
                    continue
                ts = _epoch(entry.get("timestamp"))
                if ts is None or now - ts > float(cfg.get("guard.owner_approval_minutes")) * 60 or now - ts < -60:
                    return None
                text, answers = _result_text(block, entry)
                if not any(_yes(a, _words(cfg)) for a in answers):
                    return None
                return {"text": text, "key": "answer:" + str(entry.get("uuid") or block.get("tool_use_id"))}
        return None
    except Exception:
        return None


def _path_forms(name: str) -> set[str]:
    """Spellings of one folder: as given, the long and the 8.3 short form (Windows), and the real path; all normalized
    (slashes, drive letter, case). A text may name the folder in any of them."""
    forms = {str(name)}
    try:
        if os.name == "nt" and os.path.exists(name):
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            for fn in (ctypes.windll.kernel32.GetLongPathNameW, ctypes.windll.kernel32.GetShortPathNameW):
                if fn(str(name), buf, 32768):
                    forms.add(buf.value)
        if os.path.exists(name):
            forms.add(os.path.realpath(name))
    except Exception:
        pass
    return {_normalize(f).lower() for f in forms if f}


def _in_text(name: str, texts: list[str]) -> bool:
    """A git object (branch, `stash@{N}`, workspace folder) is a whole token of one of the texts. Unlike a path
    (_approved_path), the braces of a stash ref are allowed; masks, variables and `.` are never named. A folder
    matches in any of its spellings (_path_forms)."""
    if not str(name).strip():
        return False
    spellings = _path_forms(str(name).strip()) if re.match(r"^(?:[a-zA-Z]:[/\\]|/|\\\\)", str(name)) else {_normalize(name).lower().strip()}
    lowered = [_normalize(t).lower() for t in texts if t]
    for n in spellings:
        if not n or n.strip("/") in ("", ".", "..") or any(ch in n for ch in "*?$`[]") or n.startswith("-"):
            continue
        pattern = re.compile(LEFT_EDGE + re.escape(n) + RIGHT_EDGE, re.I)
        if any(pattern.search(t) for t in lowered):
            return True
    return False


def named_approved(payload: dict | None, cfg, names: list[str], now: float | None = None) -> bool:
    """True when the owner's yes names every object of `names`: in the owner's last prompt (the window of approved()) or in
    the newest AskUserQuestion answer after it. Not spent yet (consume spends it). Used for git objects (guard.py)."""
    objects = [str(n).strip() for n in names if str(n).strip()]
    if not objects:
        return False
    spent = _used_keys()
    ev = evidence(payload, cfg, now)
    if ev is not None and ev["key"] not in spent:
        texts = [ev["window"], ev["assistant"]] if ev["short"] else [ev["window"]]
        if all(_in_text(o, texts) for o in objects):
            return True
    ans = answer_evidence(payload, cfg, now)
    return ans is not None and ans["key"] not in spent and all(_in_text(o, [ans["text"]]) for o in objects)


def _command_asked(command: str | None, ev: dict) -> bool:
    """The command text is in the owner's own reply (he typed it) or in the assistant question before his yes."""
    core = re.sub(r"\s+", " ", re.sub(r"#\s*owner-approved\b", "", command or "", flags=re.I)).strip().lower()
    if len(core) < 4:
        return False
    owner = re.sub(r"\s+", " ", ev["owner"]).lower()
    asked = re.sub(r"\s+", " ", ev["assistant_full"]).lower()
    return core in owner or (bool(asked) and core in asked)


def consume(payload: dict | None, cfg, now: float | None = None) -> None:
    """Spend the owner's current approval: the command it lifted is the only one (a second command needs a new yes).
    Both sources are spent: the newest prompt and the newest AskUserQuestion answer."""
    keys = _used_keys()
    new = []
    for found in (evidence(payload, cfg, now), answer_evidence(payload, cfg, now)):
        if found is not None and found["key"] not in keys and found["key"] not in new:
            new.append(found["key"])
    if not new:
        return
    path = _used_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps((keys + new)[-200:]), encoding="utf-8")


def command_paths(cmd: str) -> list[str]:
    """Path-like words of a command (flags, /dev/null and redirections left out) - for decisions without a target."""
    out: list[str] = []
    for w in PATH_WORD.findall(cmd or ""):
        w = w.strip("\"'`")
        if not w or w.startswith("-") or w.startswith("#") or any(w.lower().startswith(x) for x in IGNORED_PATHS):
            continue
        if w not in out:
            out.append(w)
    return out
