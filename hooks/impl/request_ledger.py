"""Request ledger (0.10.7, parts 0.10.71): every request of the owner in an orchestrator session is recorded and must be closed.

The orchestrator used to drop requests silently (a started task left half-done, a promised launch never made,
a named model replaced). The ledger is a machine record: a request is a line in `ledger.file` (JSONL, append-only),
and the turn cannot end while an old request stays open.

A message with several things is split (0.10.71): `split <id> "<thing 1>" "<thing 2>" ...` declares the parts (each
one a verbatim piece of the message); the request is closed when every part is closed. A part is a row with id
"<id>#<k>" and `parent` = <id>; the declaration is a row with id "<id>#split".

Hook modes (hooks.json; the orchestrator-session check is the same as in after_compact.py):
  prompt  - UserPromptSubmit: a request-like owner message is appended with status "open".
  stop    - Stop: open rows older than `ledger.grace_min` minutes - one block per turn (stop_hook_active loop guard).
  start   - SessionStart (startup, compact): the open rows go into the context.
CLI modes (scripts/ledger.sh):
  split <id> "<thing 1>" "<thing 2>" [...]
  close <id> (--task N [--agent NAME] | --answered | --declined "why")        one-thing request
  close <id> --part "<words>" (--task N [...] | --answered | --declined "why") [--part ...]   split request
  list
--answered is refused while the text has a work verb (`ledger.work_verbs`); --task N is refused when N is not a row
of the open registry (`paths.open_items`, when it is set).

Closing is a new line with the same id and status "closed" (the file is never rewritten). Fail-open: any error - silence.
Config: ledger.enabled, ledger.file, ledger.grace_min, ledger.work_verbs, paths.open_items.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from config import stop_block_mark, stop_loop_skip  # noqa: E402

TEXT_STORE = 4000   # the stored text; a part must be a verbatim piece of it
TEXT_SHOW = 1500    # the text shown by list and by the hooks; a longer one is cut with "..."
MAX_LISTED = 10

# A message is a request when it asks a question or contains a verb of a request (ru + en). False positives are allowed.
REQUEST = re.compile(
    r"\?|\b(сдела|проверь|провер|запусти|запуст|добавь|исправ|покажи|покаж|напиши|перенес|убери|удали|объясни"
    r"|посмотри|найди|почини|обнови|закро|включи|выключи|сверь|расскажи|давай|нужно|надо|хочу|запиш|реши|поменя"
    r"|измени|создай|установи|настро|продолж|заверш|возьми|верни|отмени|перезапусти|вычисти|пришли|переделай"
    r"|please|make|run|fix|check|add|remove|update|show|write|create|test|deploy|merge|push|build|start|launch"
    r"|explain|find|review|implement|install|restart|stop|close|delete|rename|change|tell|send|finish|continue)",
    re.I | re.U)
NOISE_PREFIXES = ("<task-notification", "<system-reminder", "<command-", "<local-command")
# 0.10.73 (980): a message of our own background agent, with or without the wrapper line before it
AGENT_WRAPPER = "Another Claude session sent a message:"
AGENT_MESSAGE = "<agent-message"


def allow() -> None:
    sys.exit(0)


def is_request(text: str) -> bool:
    """A request: not a notification, not a system insert, not only quoted model text, and a verb or a question."""
    s = (text or "").strip()
    if not s or s.startswith(NOISE_PREFIXES) or "<system-reminder" in s or "<task-notification" in s:
        return False
    body = s[len(AGENT_WRAPPER):].lstrip() if s.startswith(AGENT_WRAPPER) else s
    if body.startswith(AGENT_MESSAGE):
        return False  # 0.10.73 (980): our agent's message is not the owner's request
    lines = [ln for ln in s.splitlines() if ln.strip()]
    if lines and all(ln.lstrip().startswith(">") for ln in lines):
        return False  # only a quote of the model's answer
    return bool(REQUEST.search(s))


def flat(text: str) -> str:
    """The text with every run of whitespace as one space: the form the rows and the parts are compared in."""
    return " ".join(str(text or "").split())


def work_hits(text: str, verbs: list[str]) -> list[str]:
    """The roots of `verbs` found in the text. A Cyrillic root matches inside a word (prefixes like "po" are common
    in Russian verbs); a Latin root matches at the start of a word."""
    low = str(text or "").casefold()
    hits = []
    for root in verbs:
        r = str(root).casefold().strip()
        if not r:
            continue
        pat = (r"\b" + re.escape(r)) if r.isascii() else re.escape(r)
        if re.search(pat, low):
            hits.append(str(root))
    return hits


def row_id(session: str, text: str, ts: float) -> str:
    return hashlib.sha256(f"{ts:.6f}|{session}|{text}".encode("utf-8", "replace")).hexdigest()[:10]


def read_rows(path: Path) -> dict[str, dict]:
    """The latest state of every row: id -> row. A request is "<id>", its parts "<id>#<k>", its declaration
    "<id>#split". Broken lines are skipped."""
    rows: dict[str, dict] = {}
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except Exception:
            continue
        if isinstance(row, dict) and row.get("id"):
            rows[str(row["id"])] = row  # the file is append-only: the last line of an id is its state
    return rows


def is_split(rows: dict[str, dict], rid: str) -> bool:
    return f"{rid}#split" in rows


def parts_of(rows: dict[str, dict], rid: str) -> list[dict]:
    return sorted((r for r in rows.values() if str(r.get("parent") or "") == rid and "part" in r),
                  key=lambda r: int(r.get("part", 0)))


def open_rows(path: Path) -> list[dict]:
    """Open requests and open parts. A split request is not a row of its own: its parts are."""
    rows = read_rows(path)
    out = [r for r in rows.values()
           if r.get("kind") != "split" and r.get("status") == "open" and not is_split(rows, str(r.get("id")))]
    return sorted(out, key=lambda r: r.get("ts", 0))


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def is_orchestrator(data: dict) -> bool:
    import transcript
    return transcript.is_orchestrator_session(data.get("transcript_path"), data.get("session_id"))


def load_cfg():
    from config import load
    return load()


def ledger_file(cfg) -> Path:
    return cfg.path("ledger.file")


def verbs(cfg) -> list[str]:
    return [str(v) for v in (cfg.get("ledger.work_verbs") or [])]


def script_path() -> str:
    """The closing command for the model: plugin scripts/ledger.sh with forward slashes (works in Git Bash)."""
    return (HERE.parent.parent / "scripts" / "ledger.sh").as_posix()


def close_hint() -> str:
    return (f'several things: split <id> "<thing 1>" "<thing 2>" ..., then bash "{script_path()}" close <id> '
            f'--part "<words>" --task <N> | --answered | --declined "<why>"; one thing: close <id> --task <N> '
            f'[--agent <name>] | --answered | --declined "<why>"')


def shown(text: str) -> str:
    text = str(text or "")
    return text if len(text) <= TEXT_SHOW else text[:TEXT_SHOW] + "..."


def describe(row: dict, now: float) -> str:
    age = int((now - float(row.get("ts", now))) / 60)
    return f'{row.get("id")} ({age} min): {shown(row.get("text", ""))}'


# ---------- hook modes ----------

def on_prompt(data: dict) -> None:
    cfg = load_cfg()
    if not cfg.get("ledger.enabled") or not is_orchestrator(data):
        return
    text = str(data.get("prompt") or "")
    if not is_request(text):
        return
    now = time.time()
    session = str(data.get("session_id") or "nosession")
    append(ledger_file(cfg), {"id": row_id(session, text, now), "ts": round(now, 3),
                              "session_id": session, "text": flat(text)[:TEXT_STORE], "status": "open"})


def on_stop(data: dict) -> None:
    if stop_loop_skip("request_ledger.py", data):
        return  # one block per turn: the model already got the reason in this turn
    cfg = load_cfg()
    if not cfg.get("ledger.enabled") or not is_orchestrator(data):
        return
    now = time.time()
    grace = float(cfg.get("ledger.grace_min")) * 60
    old = [r for r in open_rows(ledger_file(cfg)) if now - float(r.get("ts", now)) > grace]
    if not old:
        return
    lines = "\n".join("- " + describe(r, now) for r in old[:MAX_LISTED])
    more = f"\n(and {len(old) - MAX_LISTED} more)" if len(old) > MAX_LISTED else ""
    reason = ("OPEN REQUESTS (request_ledger.py): the owner's requests below are not closed. For each one: do it "
              "(then close with the task number and the agent), or give the answer (close --answered), or refuse with "
              "the reason (close --declined \"why\"). Do not end the turn with them open.\n"
              f"{lines}{more}\nClose command: {close_hint()}")
    stop_block_mark("request_ledger.py", data)
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=True))


def on_start(data: dict) -> None:
    if data.get("source", "startup") not in ("startup", "compact"):
        return
    cfg = load_cfg()
    if not cfg.get("ledger.enabled") or not is_orchestrator(data):
        return
    now = time.time()
    rows = open_rows(ledger_file(cfg))
    if not rows:
        return
    text = ("OPEN REQUESTS of the owner (request_ledger.py): close each one before the next step - do it, or close "
            "with the task number, or answer, or refuse with the reason.\n"
            + "\n".join("- " + describe(r, now) for r in rows[:MAX_LISTED])
            + f"\nClose command: {close_hint()}")
    # ASCII-escaped: on Windows a pipe to the host may use a non-UTF-8 code page, and Cyrillic would fail to print
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
                     ensure_ascii=True))


# ---------- CLI ----------

def registry_check(cfg, task: str) -> str | None:
    """--task N needs a row N in the open registry when `paths.open_items` is set; not set - not checked."""
    rel = str(cfg.get("paths.open_items") or "").strip()
    if not rel:
        return None
    try:
        lines = cfg.path("paths.open_items").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    pat = re.compile(r"^\|\s*" + re.escape(task) + r"\s*\|")
    if any(pat.match(ln) for ln in lines):
        return None
    return (f"task {task} is not a row of the open registry ({rel}): add its row first (scripts/ops/open.sh), "
            f"then close with --task {task}")


def check_resolution(cfg, kind: str, value: str, text: str) -> str | None:
    if kind == "answered":
        hits = work_hits(text, verbs(cfg))
        if hits:
            return ("--answered refused: the text has work (" + ", ".join(hits) + "). Name each thing with "
                    "split <id> \"...\" \"...\", then close each part with --task N or --declined \"why\".")
    if kind == "task":
        return registry_check(cfg, value)
    return None


def parse_resolution(tokens: list[str], i: int):
    """One resolution at tokens[i]: --task N [--agent NAME] | --answered | --declined "why".
    Returns (kind, value, fields, next index); raises ValueError."""
    t = tokens[i] if i < len(tokens) else ""
    if t == "--task" and i + 1 < len(tokens) and tokens[i + 1].strip():
        task = tokens[i + 1].strip()
        fields = {"resolution": f"task {task}"}
        j = i + 2
        if j + 1 < len(tokens) and tokens[j] == "--agent" and tokens[j + 1].strip():
            fields["agent"] = tokens[j + 1].strip()
            j += 2
        if j < len(tokens) and tokens[j] == "--one-thing":  # 0.10.71: the owner's text is one thing, stated here
            fields["one_thing"] = True
            j += 1
        return "task", task, fields, j
    if t == "--answered":
        return "answered", "", {"resolution": "answered"}, i + 1
    if t == "--declined" and i + 1 < len(tokens) and tokens[i + 1].strip():
        why = tokens[i + 1].strip()
        return "declined", why, {"resolution": "declined: " + why}, i + 2
    raise ValueError("close needs one of: --task N [--agent NAME] | --answered | --declined \"why\"")


def parse_groups(tokens: list[str]):
    """--part "<words>" <resolution>, repeated. Returns [(part, kind, value, fields)]; raises ValueError."""
    groups, i = [], 0
    while i < len(tokens):
        if tokens[i] != "--part" or i + 1 >= len(tokens) or not tokens[i + 1].strip():
            raise ValueError("expected --part \"<words of the owner>\" before a resolution")
        part = flat(tokens[i + 1])
        kind, value, fields, i = parse_resolution(tokens, i + 2)
        groups.append((part, kind, value, fields))
    return groups


def cli_split(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: ledger.sh split <id> \"<thing 1>\" \"<thing 2>\" [...]", file=sys.stderr)
        return 2
    rid, parts = argv[0], [flat(p) for p in argv[1:]]
    if any(not p for p in parts):
        print("split: an empty thing", file=sys.stderr)
        return 2
    if len(parts) < 2:
        print("split needs two or more things; one thing - close --task N directly", file=sys.stderr)
        return 2
    cfg = load_cfg()
    path = ledger_file(cfg)
    rows = read_rows(path)
    row = rows.get(rid)
    if row is None or row.get("status") != "open" or row.get("parent"):
        print(f"no open request with id {rid} in {path}", file=sys.stderr)
        return 1
    if is_split(rows, rid):
        print(f"request {rid} is already split: close its parts with --part", file=sys.stderr)
        return 1
    text = flat(row.get("text", ""))
    missing = [p for p in parts if p not in text]
    if missing:
        print("split refused: each thing must be a verbatim piece of the owner's message; not found: "
              + " | ".join(missing[:3]), file=sys.stderr)
        return 2
    # 0.10.71: what the named things leave out of the message must not vanish with the request
    rest = text
    for p in parts:
        rest = rest.replace(p, " ", 1)
    rest = flat(rest)
    rest_hits = work_hits(rest, verbs(cfg))
    if rest_hits:
        print(f"split refused: the rest of the message has work ({', '.join(rest_hits)}) and is not named: {rest}",
              file=sys.stderr)
        print(f"Add it as a thing: split {rid} " + " ".join(f'"{p}"' for p in parts) + f' "{rest}"',
              file=sys.stderr)
        return 2
    uncovered = rest and ("?" in rest or sum(ch.isalpha() for ch in rest) > 20)
    now = round(time.time(), 3)
    append(path, {"id": f"{rid}#split", "kind": "split", "parent": rid, "ts": now, "parts": len(parts)})
    for k, p in enumerate(parts, 1):
        append(path, {"id": f"{rid}#{k}", "parent": rid, "part": k, "ts": now,
                      "session_id": row.get("session_id"), "status": "open", "text": p})
    if uncovered:
        print(f"not covered: {rest}")
    print(f"split {rid} into {len(parts)} parts")
    return 0


def cli_close(argv: list[str]) -> int:
    if not argv:
        print("usage: ledger.sh close <id> (--task N [--agent NAME] | --answered | --declined \"why\")", file=sys.stderr)
        print("       ledger.sh close <id> --part \"<words>\" (--task N | --answered | --declined \"why\") [--part ...]",
              file=sys.stderr)
        return 2
    rid, rest = argv[0], argv[1:]
    cfg = load_cfg()
    path = ledger_file(cfg)
    rows = read_rows(path)
    row = rows.get(rid)
    if row is None:
        print(f"no request with id {rid} in {path}", file=sys.stderr)
        return 1
    if row.get("parent"):
        print(f"{rid} is a part: close its request {row.get('parent')} with --part \"<words>\"", file=sys.stderr)
        return 2
    if is_split(rows, rid):
        if not rest or rest[0] != "--part":
            print("request is split: close each part with --part \"<words>\" <resolution>", file=sys.stderr)
            return 2
        try:
            groups = parse_groups(rest)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        parts = parts_of(rows, rid)
        plan, seen = [], set()
        for part, kind, value, fields in groups:
            exact = [p for p in parts if flat(p.get("text")) == part]
            near = [p for p in parts if part and part in flat(p.get("text"))]
            cands = exact or near
            if len(cands) != 1:
                print(("no part matches: " if not cands else "several parts match, use the exact words: ") + part,
                      file=sys.stderr)
                return 2
            target = cands[0]
            if target.get("status") != "open" or target["id"] in seen:
                print("part already closed or named twice: " + part, file=sys.stderr)
                return 2
            seen.add(target["id"])
            err = check_resolution(cfg, kind, value, target.get("text", ""))
            if err:
                print(err, file=sys.stderr)
                return 2
            plan.append((target, fields))
        now = round(time.time(), 3)
        for target, fields in plan:
            close = {"id": target["id"], "parent": rid, "part": target["part"], "ts": now, "status": "closed",
                     "text": target.get("text", ""), **fields}
            append(path, close)
            print(f"closed {target['id']}: {fields['resolution']}")
        return 0
    if rest and rest[0] == "--part":
        print(f"request {rid} is not split: split <id> \"...\" first, or close <id> --task N", file=sys.stderr)
        return 2
    try:
        kind, value, fields, nxt = parse_resolution(rest, 0)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if nxt != len(rest):
        print("close needs one of: --task N [--agent NAME] | --answered | --declined \"why\"", file=sys.stderr)
        return 2
    text = row.get("text", "")
    if kind == "task" and not fields.get("one_thing"):
        hits = work_hits(text, verbs(cfg))
        if len(hits) >= 2 or len(text) > 200:  # several things may be in one request: the owner's words, whole
            print(f"--task refused: the text may be several things (work verbs: {', '.join(hits) or 'none'}; "
                  f"{len(text)} characters). Text: {text}", file=sys.stderr)
            print(f"Split it: split {rid} \"<thing 1>\" \"<thing 2>\" ..., then close each part with --part. "
                  f"Or state that it is one thing: close {rid} --task {value} --one-thing", file=sys.stderr)
            return 2
    err = check_resolution(cfg, kind, value, text)
    if err:
        print(err, file=sys.stderr)
        return 2
    close = {"id": rid, "ts": round(time.time(), 3), "status": "closed", "text": text, **fields}
    append(path, close)
    print(f"closed {rid}: {fields['resolution']}")
    return 0


def split_lines(rows: dict[str, dict], now: float) -> list[tuple[float, str]]:
    """A split request with an open part: its header and every part, each open or closed by what."""
    out = []
    for marker in rows.values():
        if marker.get("kind") != "split":
            continue
        rid = str(marker.get("parent"))
        parts = parts_of(rows, rid)
        if not any(p.get("status") == "open" for p in parts):
            continue
        closed = sum(1 for p in parts if p.get("status") != "open")
        body = "\n".join(
            f"  {p['id']} [{'open' if p.get('status') == 'open' else 'closed: ' + str(p.get('resolution'))}]: "
            f"{shown(p.get('text', ''))}" for p in parts)
        out.append((float(marker.get("ts", now)), f"{rid} (split, {closed}/{len(parts)} closed):\n{body}"))
    return out


def cli_list() -> int:
    cfg = load_cfg()
    path = ledger_file(cfg)
    rows = read_rows(path)
    now = time.time()
    items = [(float(r.get("ts", now)), describe(r, now)) for r in open_rows(path) if not r.get("parent")]
    items += split_lines(rows, now)
    if not items:
        print("no open requests")
    for _, line in sorted(items, key=lambda x: x[0]):
        print(line)
    return 0


def main(argv: list[str]) -> int:
    try:  # Cyrillic in the CLI output: a Windows pipe may use a non-UTF-8 code page
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    mode = argv[0] if argv else ""
    if mode == "close":
        return cli_close(argv[1:])
    if mode == "split":
        return cli_split(argv[1:])
    if mode == "list":
        return cli_list()
    data: dict = {}
    if mode in ("prompt", "stop", "start"):
        try:
            data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
        except Exception:
            allow()
        {"prompt": on_prompt, "stop": on_stop, "start": on_start}[mode](data)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)  # fail-open
