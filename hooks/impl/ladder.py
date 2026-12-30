#!/usr/bin/env python
"""Model ladder accounting (every executor attempt is data for tables and charts:
which model handles which task class, how many errors, how much it thinks, how much it spends).

Live data: `output/orchestrator/ladder/attempts.jsonl` (one line - one attempt) and `baseline.jsonl` (tasks before
the ladder) in the main copy - outside git. The snapshot for a commit is `docs/ladder/*.jsonl` (`snapshot` command,
at merge time). The schema is described in `docs/model-ladder.md`, the classes in the file named by
`ladder.classes_file` (rules, in your project's git).
The `auto` field is recomputed by the `collect` collector from the agent transcript
(`~/.claude/projects/<project>/<session>/subagents/agent-<id>.jsonl`, metadata next to it in `agent-<id>.meta.json`).

Commands (`.claude/hooks/py.sh ladder.py <command>`):
  start   --attempt ID --task N --class C --step S --model M --effort E [--prev ID] [--file F]
  close   ID --outcome accepted|escalated|abandoned [--rounds N] [--violation kind:note]... [--findings N]
          [--questions N] [--tests P/F] [--reason TEXT] [--notes TEXT] --economy TEXT (required, 15+ chars)
          [--check "<requirement> => <evidence>"]... (accepted: one per owner request of the task, at least one)
  collect [ID | --all-running | --all] [--file F]
  report  [--file F]
  export  --csv PATH [--file F]
  orch    [--session ID|PATH] - turns of the orchestrator session by task: the usage of each model reply
          is attributed to the agent task if the turn started with a <task-notification>, otherwise "user/other".
          Writes `orch.jsonl` in the live data and prints a table; `report` adds a line about the orchestrator.
Hook modes (JSON on stdin, Claude Code):
  hook-pre   PreToolUse[Agent]  - a background agent (no run_in_background or true; not fork; not in ladder.exempt_agent_types
                                  unless the prompt names a task, ladder.task_ref_regex) without a LADDER line,
                                  with a mismatched step, or above its class start without prev (escalated) or
                                  LADDER-OVERRIDE - deny.
  hook-post  PostToolUse[Agent] - record a running attempt (agentId from the response), prev=<id> - into prev_attempt.
  hook-stop  Stop               - collect running attempts; a finished attempt that is not closed - block once.
Hooks stay silent for subagents (there is `agent_id` in the hook data). Any hook error - silence (fail-open).
Writes are atomic: a temp file and a replace. Step: model x effort by the table in `model-ladder.md`.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 1
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config as _config  # noqa: E402  (orchestra.json parser)
import transcript as _transcript  # noqa: E402  (the owner's last message)
_CFG = _config.load()
ROOT = Path(os.environ.get("LADDER_ROOT") or _CFG.project_dir)
LADDER_DIR = Path(os.environ.get("LADDER_DIR") or _CFG.path("paths.ladder_dir"))
PROJECTS = Path(os.environ.get("LADDER_PROJECTS") or Path.home() / ".claude" / "projects")
# 0.10.58 (task 807): more transcript roots, e.g. the projects folder of a second account (its own config folder);
# the key ladder.transcript_dirs, empty by default. Searched after PROJECTS.
EXTRA_PROJECTS = [Path(os.path.expanduser(str(p))) for p in _CFG.get("ladder.transcript_dirs") if str(p).strip()]
STATE_DIR = Path(os.environ.get("LADDER_STATE") or _CFG.path("paths.state_dir"))
BOARD = Path(os.environ.get("LADDER_BOARD") or _CFG.path("paths.board"))
# Live data (changes on every agent start and every orchestrator turn) - outside git, like board.md.
# Only `snapshot` (into docs/ladder/) puts data into git, at merge time.
LIVE_DIR = Path(os.environ.get("LADDER_LIVE") or STATE_DIR / "ladder")
FILES = ("attempts.jsonl", "baseline.jsonl")
MODELS = ("haiku", "sonnet", "opus")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
OUTCOMES = ("running", "accepted", "escalated", "abandoned")
VIOLATION_KINDS = ("script-edit", "hook-bypass", "stale-main", "main-copy", "false-done", "other")
MIN_LEVEL = dict(_CFG.get("ladder.min_level"))  # class -> minimum step (parameter ladder.min_level)
CLASS_START = {k: int(v) for k, v in dict(_CFG.get("ladder.class_start")).items()}  # class -> starting step
EXEMPT_TYPES = set(_CFG.get("ladder.exempt_agent_types"))  # agent types the hook does not check (fork is always exempt)
# An exempt type is checked again when its prompt names a task number (ladder.task_ref_regex) or has a `LADDER:` line.
TASK_REF_RE = re.compile(str(_CFG.get("ladder.task_ref_regex") or r"(?!)"))
STOP_AGE_SEC = 30 * 60
LADDER_RE = re.compile(r"LADDER:\s*task=(\S+)\s+class=(\S+)\s+step=(\d+)")
PREV_RE = re.compile(r"\bprev=([A-Za-z0-9_-]+)")
# Explicit reason for a start above the class's starting step: the line LADDER-OVERRIDE: <reason, 20+ characters>.
OVERRIDE_RE = re.compile(r"LADDER-OVERRIDE:[ \t]*([^\n]*)")
OVERRIDE_MIN = 20
# The owner named the model in their last message -> a refusal of the model/effort/step/class start is an
# `ask` (or, in bypassPermissions, a deny that sends the model to AskUserQuestion). Switch: ladder.ask_on_user_order.
ASK_ON_ORDER = bool(_CFG.get("ladder.ask_on_user_order"))
# Switch of the pre-launch checks (hook-pre): false - the ladder only counts attempts, it refuses no launch.
# Default true (0.10.62, task 893): an unset key means the check is on; only an explicit false turns it off.
ENFORCE = bool(_CFG.get("ladder.enforce"))
# permission modes where a PreToolUse `ask` opens a window (docs: bypassPermissions shows none for hook asks)
ASK_MODES = ("default", "acceptEdits", "auto")
# the owner's choice after AskUserQuestion: the line that lets the relaunch through (checked against the transcript)
CHOICE_RE = re.compile(r"LADDER-OWNER-CHOICE:[ \t]*([^\n]*)")
# model family -> words that name it in the owner's message (any case; Russian forms as the owner types them)
MODEL_NAMES = {"fable": ("fable", "фейбл"), "opus": ("opus", "опус"), "sonnet": ("sonnet", "сонет"),
               "haiku": ("haiku", "хайку")}
SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
# Text that names a model but is not the owner's order - pasted_content blocks, quote lines, quoted text.
PASTED_RE = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content>", re.S | re.I)
QUOTE_LINE_RE = re.compile(r"^[ \t]*>.*$", re.M)
QUOTED_RE = re.compile(r"«[^»\n]*»|\"[^\"\n]*\"|``[^`\n]*``|`[^`\n]*`|''[^'\n]*''|(?<!\w)'[^'\n]*'(?!\w)")
# Board row that marks an attempt as finished: RU "ВЛИТО" (merged) or "снят" (dropped), EN "MERGED" or "dropped".
BOARD_DONE_RE = re.compile(r"ВЛИТО|снят|MERGED|dropped", re.I)
# Orchestrator session: project folder under ~/.claude/projects.
ORCH_PROJECT = Path(os.environ.get("LADDER_ORCH_DIR") or PROJECTS / str(ROOT).replace(":", "-").replace("\\", "-").replace("/", "-"))
# API list prices (check them against the current price list), dollars per 1M tokens: input, cache write, cache read, output
PRICES = {
    "opus": (4.0, 5.0, 0.20, 20.0),
    "sonnet": (2.0, 2.5, 0.10, 10.0),
    "haiku": (0.10, 0.125, 0.01, 0.50),
    "fable": (8.0, 10.0, 0.20, 40.0),
}
NOTIFY_RE = re.compile(r"<task-id>([^<\s]+)</task-id>")
GENERAL = "user/other"
LEGACY_GENERAL = ("пользователь/прочее",)  # old orch.jsonl records
AUTO_KEYS = ("input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens", "thinking_tokens",
             "api_calls", "tool_calls", "tool_errors", "hook_blocks", "wall_ms", "resumes", "peak_context_tokens",
             "first_call_tokens", "calls_under_100k", "calls_under_100k_share", "avg_context_tokens")
RECORD_KEYS = ("schema", "attempt", "task", "class", "step", "model", "effort", "prev_attempt", "started", "ended",
               "outcome", "escalate_reason", "rounds_red", "violations", "orchestrator_findings", "questions",
               "tests", "notes", "economy", "checks", "auto", "override")
# agent context size at peak, above which report writes "context bloated" (key ladder.context_warn_tokens)
CONTEXT_WARN_TOKENS = int(_CFG.get("ladder.context_warn_tokens"))
# threshold of a "short" API call for calls_under_100k: a request below 100 000 tokens
SMALL_CALL_TOKENS = 100_000
# minimum length of the "economy" note on close
ECONOMY_MIN = 15
# close --check "<requirement> => <evidence>": switch and the words refused as evidence (config.py)
ACCEPT_CHECKS = bool(_CFG.get("ladder.accept_checks"))
CHECK_EMPTY = {str(w).strip().casefold() for w in _CFG.get("ladder.check_empty_words")}
CHECK_EVIDENCE_MIN = 15
REQUEST_TEXT_SHOWN = 200


# ---------- scale and classes ----------

def step_of(model, effort):
    """Step 1-15 by model and effort (table model-ladder.md); None if the pair is not in the table."""
    m = (model or "").lower()
    e = (effort or "").lower()
    base = next((i for i, n in enumerate(MODELS) if n in m), None)
    if base is None or e not in EFFORTS:
        return None
    return base * len(EFFORTS) + EFFORTS.index(e) + 1


def load_classes():
    path = ROOT / _CFG.get("ladder.classes_file")
    if not path.is_file():
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^- `([a-z0-9-]+)`\s*[-—:]\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


# ---------- data files ----------

def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_jsonl(path):
    """Rows of a JSON Lines file. A broken line is skipped with a warning: one bad line must not
    switch off the ladder guards, the rest is read."""
    if not path.is_file():
        return []
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            sys.stderr.write(f"ladder: skipped a broken line {n} of {path.name}\n")
    return rows


LOCK_WAIT_SEC = 10
LOCK_STALE_SEC = 30


@contextmanager
def journal_lock(path):
    """Exclusive section over one journal file: a lock folder next to it. mkdir is atomic on every platform; a lock
    older than LOCK_STALE_SEC is taken over. Every read-modify-write of a journal runs inside this section."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    deadline = time.time() + LOCK_WAIT_SEC
    while True:
        try:
            os.mkdir(lock)
            break
        except (FileExistsError, PermissionError):  # Windows reports a folder being removed as PermissionError
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_SEC:
                    os.rmdir(lock)
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                raise TimeoutError(f"lock {lock.name} is busy")
            time.sleep(0.05)
    try:
        yield
    finally:
        os.rmdir(lock)


@contextmanager
def journals_locked(paths):
    """Several journals at once, always in the same (sorted) order, so two callers cannot wait for each other."""
    with ExitStack() as stack:
        for p in sorted({Path(x) for x in paths}, key=str):
            stack.enter_context(journal_lock(p))
        yield


def append_record(path, row):
    """Append one line under the journal lock: parallel hook calls of one event must not lose records."""
    with journal_lock(path):
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_jsonl(path, rows):
    """Atomic write: a temp file next to it, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def new_record(attempt, task, cls, step, model, effort, prev=None):
    return {
        "schema": SCHEMA, "attempt": attempt, "task": task, "class": cls, "step": int(step), "model": model,
        "effort": effort, "prev_attempt": prev, "started": now_iso(), "ended": None, "outcome": "running",
        "escalate_reason": None, "rounds_red": None, "violations": [], "orchestrator_findings": None,
        "questions": None,
        "tests": {"passed": None, "failed": None}, "notes": "", "auto": {}, "override": None,
    }


def targets(name=None):
    """Files to search: one (--file) or both."""
    if not name:
        return [LIVE_DIR / f for f in FILES]
    p = Path(name)
    return [p if p.is_absolute() or p.parent != Path(".") else LIVE_DIR / name]


def find_record(attempt):
    for path in targets():
        rows = read_jsonl(path)
        for i, r in enumerate(rows):
            if r.get("attempt") == attempt:
                return path, rows, i
    return None, None, None


# ---------- agent transcript ----------

def find_transcript(agent_id):
    if not agent_id:
        return None
    name = f"agent-{agent_id}.jsonl"
    for root in [PROJECTS, *EXTRA_PROJECTS]:
        if not root.is_dir():
            continue
        for pat in (f"*/*/subagents/{name}", f"*/subagents/{name}"):
            for p in root.glob(pat):
                return p
    return None


def read_meta(agent_id):
    t = find_transcript(agent_id)
    if t is None:
        return None, None
    meta_path = t.with_name(f"agent-{agent_id}.meta.json")
    if not meta_path.is_file():
        return t, None
    return t, json.loads(meta_path.read_text(encoding="utf-8"))


def _text_of(block):
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(str(b.get("text", "")) for b in c if isinstance(b, dict))
    return ""


def _parse_ts(t):
    return datetime.fromisoformat(t.replace("Z", "+00:00"))


def parse_transcript(path):
    """Counters from the transcript. Usage is taken by the unique message id: streaming writes one message several
    times (checked on a transcript of 171 lines, 99 messages, identical usage), otherwise the tokens would be counted twice."""
    usage_by_id = {}
    tool_ids = set()
    tool_errors = 0
    hook_blocks = 0
    plain_user = 0
    stamps = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("timestamp"):
            stamps.append(r["timestamp"])
        msg = r.get("message") or {}
        content = msg.get("content")
        if r.get("type") == "assistant":
            if msg.get("id") and msg.get("usage"):
                usage_by_id[msg["id"]] = msg["usage"]
            for b in content or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tool_ids.add(b.get("id"))
        elif r.get("type") == "user":
            if isinstance(content, str):
                plain_user += 1
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    text = _text_of(b)
                    if b.get("is_error"):
                        tool_errors += 1
                    if re.search(r"hook|хук", text, re.I) and re.search(r"deny|denied|block|заблок|запрет", text, re.I):
                        hook_blocks += 1
    agg = {k: 0 for k in AUTO_KEYS}
    ctx_sizes = []  # size of each API call request, in order of first appearance
    for u in usage_by_id.values():
        agg["input_tokens"] += u.get("input_tokens", 0) or 0
        agg["cache_read_tokens"] += u.get("cache_read_input_tokens", 0) or 0
        agg["cache_creation_tokens"] += u.get("cache_creation_input_tokens", 0) or 0
        agg["output_tokens"] += u.get("output_tokens", 0) or 0
        agg["thinking_tokens"] += (u.get("output_tokens_details") or {}).get("thinking_tokens", 0) or 0
        # context size of one API call: the whole input (new, from the read cache and the cache write)
        ctx = (u.get("input_tokens", 0) or 0) + (u.get("cache_read_input_tokens", 0) or 0) \
            + (u.get("cache_creation_input_tokens", 0) or 0)
        agg["peak_context_tokens"] = max(agg["peak_context_tokens"], ctx)
        ctx_sizes.append(ctx)
    agg["api_calls"] = len(usage_by_id)
    # first request, number of short calls and average request size
    if ctx_sizes:
        agg["first_call_tokens"] = ctx_sizes[0]
        agg["calls_under_100k"] = sum(1 for c in ctx_sizes if c < SMALL_CALL_TOKENS)
        agg["calls_under_100k_share"] = round(agg["calls_under_100k"] / len(ctx_sizes), 2)
        agg["avg_context_tokens"] = round(sum(ctx_sizes) / len(ctx_sizes))
    agg["tool_calls"] = len(tool_ids)
    agg["tool_errors"] = tool_errors
    agg["hook_blocks"] = hook_blocks
    agg["wall_ms"] = 0
    if stamps:
        try:
            agg["wall_ms"] = int((_parse_ts(max(stamps)) - _parse_ts(min(stamps))).total_seconds() * 1000)
        except ValueError:
            pass
    agg["resumes"] = max(0, plain_user - 1)
    agg["_first"] = min(stamps) if stamps else None
    agg["_last"] = max(stamps) if stamps else None
    return agg


# A background launch: "Command running in background with ID: <id>", or a foreground command that outlived its timeout and
# was moved to the background: "... was moved to the background (ID: <id>)" (0.10.58, task 807).
BG_LAUNCH_RE = re.compile(r"(?:running in background with ID: |moved to the background \(ID: )(\w+)")
BG_DONE_RE = re.compile(r"<task-id>(\w+)</task-id>")


def live_background(path):
    """Ids of the background commands of the agent that have no completion notice in its transcript (0.10.56).
    A launch is the tool_result "Command running in background with ID: <id>"; the completion comes later as a user
    message with "<task-id><id></task-id>" (task-notification). A non-empty set: the agent is waiting on its own
    background work, its turn has not really ended, the attempt is not finished."""
    if path is None:
        return set()
    launched, done = set(), set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "background" not in line and "task-id" not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("type") != "user":
            continue
        content = (r.get("message") or {}).get("content")
        texts = [content] if isinstance(content, str) else []
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict):
                texts.append(_text_of(b) if b.get("type") == "tool_result" else str(b.get("text", "")))
                if b.get("type") == "tool_result":
                    launched.update(BG_LAUNCH_RE.findall(_text_of(b)))
        for text in texts:
            done.update(BG_DONE_RE.findall(text))
    return launched - done


def agent_finished(agent_id):
    """The agent ended its turn (meta finished) and has no live background command (0.10.56)."""
    t, meta = read_meta(agent_id)
    return bool(meta and meta.get("finished") and not live_background(t))


def turn_state(path):
    """Where the agent's turn stands by its journal. Returns (state, ended):
    "finished" + the time of the last end_turn line - the agent ended its turn and nothing came after it;
    "working" - a line came after the last end_turn (the orchestrator's message via SendMessage or a background
    notice: the agent is working again), or the agent waits on its background command;
    (None, None) - no end_turn line in the journal, or no journal: the state is not known from it.
    The meta file is not used: a resumed agent's meta loses the field finished (seen in a real journal)."""
    if path is None or not path.is_file():
        return None, None
    seen_end, end_ts, after = False, None, False
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        kind = r.get("type")
        if kind == "assistant":
            if ((r.get("message") or {}).get("stop_reason")) == "end_turn":
                seen_end, end_ts, after = True, r.get("timestamp"), False
            elif seen_end:
                after = True
        elif kind == "user" and seen_end:
            after = True
    if not seen_end:
        return None, None
    if after or live_background(path):
        return "working", None
    return "finished", end_ts


def last_stamp(path):
    """Epoch seconds of the last timestamped line of a journal (946); None when there is no such line."""
    last = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            ts = json.loads(line).get("timestamp")
        except (ValueError, AttributeError):
            continue
        if ts:
            last = ts
    return _epoch(last)


def collect_one(rec):
    """Recompute auto and (if empty) started/ended from the transcript. Returns True if the transcript was found."""
    t, meta = read_meta(rec.get("attempt"))
    if t is None:
        return False
    agg = parse_transcript(t)
    first, last = agg.pop("_first"), agg.pop("_last")
    auto = {k: agg[k] for k in AUTO_KEYS}
    auto["collected"] = now_iso()
    rec["auto"] = auto
    if first:
        rec["started"] = first  # the time from the transcript is more precise than the attempt record time
    if meta and meta.get("finished") and live_background(t):
        rec["ended"] = None  # waiting on its own background work: not ended (0.10.56)
    elif meta and meta.get("finished") and last:
        rec["ended"] = last
    state, ended = turn_state(t)  # the journal decides: a resumed agent is not ended
    if state == "working":
        rec["ended"] = None
    elif state == "finished" and ended:
        rec["ended"] = ended
    return True


# ---------- commands ----------

def cmd_start(a):
    path = targets(a.file)[0] if a.file else LIVE_DIR / "attempts.jsonl"
    if a.step < 1 or a.step > 15:
        sys.exit("step outside 1-15")
    if a.class_ not in load_classes():
        sys.exit(f"class {a.class_!r} not in {_CFG.get('ladder.classes_file')}")
    with journals_locked(targets(a.file)):
        _, rows, _ = find_record(a.attempt)
        if rows is not None:
            sys.exit(f"attempt {a.attempt} already exists")
        rows = read_jsonl(path)
        rows.append(new_record(a.attempt, a.task, a.class_, a.step, a.model, a.effort, a.prev))
        write_jsonl(path, rows)
    print(f"start {a.attempt} task={a.task} class={a.class_} step={a.step} -> {path.name}")


def parse_checks(raw):
    """--check values "<requirement> => <evidence>" -> [{"requirement", "evidence"}]. Both parts non-empty; the
    evidence is at least CHECK_EVIDENCE_MIN characters and not an empty word (ladder.check_empty_words).
    The evidence is what the orchestrator saw itself (command output, a number from a file, a preview, a hash)."""
    pairs = []
    for item in raw or []:
        req, sep, ev = item.partition("=>")
        req, ev = req.strip(), ev.strip()
        if not sep or not req or not ev:
            sys.exit(f"--check {item!r}: expected \"<requirement> => <evidence>\" with both parts non-empty")
        if len(ev) < CHECK_EVIDENCE_MIN or ev.casefold() in CHECK_EMPTY:
            sys.exit(f"--check {item!r}: evidence {ev!r} is not a proof - write what you saw yourself "
                     f"(command output, a number from a file, a preview, a hash), at least {CHECK_EVIDENCE_MIN} "
                     "characters; words like done, ok, verified, agent report are refused")
        pairs.append({"requirement": req, "evidence": ev})
    return pairs


def _epoch(value):
    """Epoch seconds of a ledger ts (a number) or of an attempt's ended (ISO 8601, "Z" suffix); None if unknown."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def last_accepted_end(task, skip_attempt=None):
    """Epoch seconds of the end of the latest accepted attempt of this task (None - there is none)."""
    ends = []
    for p in targets():
        for r in read_jsonl(p):
            if str(r.get("task")) == str(task) and r.get("outcome") == "accepted" and r.get("attempt") != skip_attempt:
                e = _epoch(r.get("ended"))
                if e is not None:
                    ends.append(e)
    return max(ends) if ends else None


def owner_requests(task, since=None):
    """(id, text) of the owner's requests (ledger.file) that carry this task: the row's task field, or a closed
    row whose resolution is "task N". The latest state of each request id counts. With `since` (epoch seconds of
    the last accepted attempt of the task) only requests opened after it count; a request without a usable ts counts."""
    latest = {}
    for row in read_jsonl(ROOT / _CFG.get("ledger.file")):
        if row.get("id"):
            latest[str(row["id"])] = row
    out = []
    for rid, row in latest.items():
        if str(row.get("task") or "") != str(task) and str(row.get("resolution") or "") != f"task {task}":
            continue
        ts = _epoch(row.get("ts"))
        if since is not None and ts is not None and ts <= since:
            continue
        out.append((rid, str(row.get("text") or "")))
    return out


def require_checks(checks, task, since=None):
    """accepted: at least one --check, and at least one per owner request of the task (after its last accepted
    attempt). Refusal lists the requests and says what to do with a request that is not about this attempt."""
    requests = owner_requests(task, since) if ACCEPT_CHECKS else []
    need = max(1, len(requests))
    if len(checks) >= need:
        return
    msg = [f"close: outcome accepted needs {need} --check (got {len(checks)}).",
           "Format: --check \"<what the owner asked> => <what you saw yourself>\". The evidence is not the agent's "
           "report: command output, a number from a file, a preview, a hash.",
           "Example: --check \"5 screens, marked figures only => 15 names in the list, unmarked figure 7 absent\""]
    if requests:
        msg.append(f"Owner requests of task {task}, one --check for each:")
        msg += [f"  {i}. {text[:REQUEST_TEXT_SHOWN]}" for i, (_, text) in enumerate(requests, 1)]
    msg.append("A request that is not about this attempt: close it in the ledger as answered or with its own task.")
    sys.exit("\n".join(msg))


def cmd_close(a):
    economy = (a.economy or "").strip()
    if len(economy) < ECONOMY_MIN:
        sys.exit("close: --economy is required - one or two sentences: where the attempt spent more than needed and "
                 f"which measure (or \"no excess: <why>\"), at least {ECONOMY_MIN} chars")
    with journals_locked(targets()):  # close has no --file: both journals are searched
        path, rows, i = find_record(a.attempt)
        if rows is None:
            sys.exit(f"attempt {a.attempt} not found")
        if a.outcome not in OUTCOMES or a.outcome == "running":
            sys.exit("outcome: accepted | escalated | abandoned")
        rec = rows[i]
        viol = []
        for v in a.violation or []:
            kind, _, note = v.partition(":")
            if kind not in VIOLATION_KINDS:
                sys.exit(f"violation {kind!r}: allowed {', '.join(VIOLATION_KINDS)}")
            viol.append({"kind": kind, "note": note.strip()})
        if a.outcome == "escalated" and not a.reason:
            sys.exit("escalated needs --reason (criterion 1-5 and text)")
        checks = parse_checks(a.check)
        if a.outcome == "accepted" and ACCEPT_CHECKS:
            require_checks(checks, rec.get("task"), last_accepted_end(rec.get("task"), a.attempt))
        rec.update({
            "outcome": a.outcome, "ended": rec.get("ended") or now_iso(),
            "escalate_reason": a.reason or rec.get("escalate_reason"),
            "violations": viol if a.violation is not None else rec.get("violations", []),
            "notes": a.notes if a.notes is not None else rec.get("notes", ""),
            "economy": economy,
            "checks": checks if a.check is not None else rec.get("checks", []),
        })
        if a.rounds is not None:
            rec["rounds_red"] = a.rounds
        if a.findings is not None:
            rec["orchestrator_findings"] = a.findings
        if a.questions is not None:
            rec["questions"] = a.questions
        if a.tests:
            p, _, f = a.tests.partition("/")
            rec["tests"] = {"passed": int(p), "failed": int(f or 0)}
        collect_one(rec)
        write_jsonl(path, rows)
    print(f"close {a.attempt} outcome={a.outcome} auto={'yes' if rec.get('auto') else 'no transcript'}")


def _collect_targets(a):
    paths = targets(a.file) if a.file else [LIVE_DIR / f for f in FILES]
    out = []
    for p in paths:
        rows = read_jsonl(p)
        for r in rows:
            if a.all or (a.all_running and r.get("outcome") == "running") or r.get("attempt") == a.attempt:
                out.append((p, rows, r))
    return out


def cmd_collect(a):
    if not (a.all or a.all_running or a.attempt):
        sys.exit("give an ID, --all-running or --all")
    by_path = {}
    n = 0
    paths = targets(a.file) if a.file else [LIVE_DIR / f for f in FILES]
    with journals_locked(paths):
        for p, rows, r in _collect_targets(a):
            if collect_one(r):
                n += 1
            by_path.setdefault(p, rows)
        for p, rows in by_path.items():
            write_jsonl(p, rows)
    print(f"collect: updated {n}")


def _load_all():
    out = []
    for p in (LIVE_DIR / f for f in FILES):
        out.extend(read_jsonl(p))
    return out


def _tokens(auto):
    """New tokens: input without cache, cache write, output. The cache read is separate (almost all of the volume
    is there, and it grows with the context length, not with the agent's work)."""
    if not auto:
        return None
    return sum(auto.get(k, 0) or 0 for k in ("input_tokens", "cache_creation_tokens", "output_tokens"))


def _fmt(n):
    return "no data" if n is None else f"{n:,}".replace(",", " ")


def _n(x):
    """Counter from review: None means unknown (not 0)."""
    return "?" if x is None else x


def _price_name(model):
    m = (model or "").lower()
    return next((k for k in PRICES if k in m), None)


def _user_text(content):
    """Text of a user message; None - a line with tool results (a continuation of the turn)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if content and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        return " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return None


def pick_orch_session(session=None):
    if session:
        p = Path(session)
        if p.is_file():
            return p
        p = ORCH_PROJECT / (session if session.endswith(".jsonl") else session + ".jsonl")
        if p.is_file():
            return p
        sys.exit(f"session not found: {session}")
    files = [p for p in ORCH_PROJECT.glob("*.jsonl") if p.is_file()] if ORCH_PROJECT.is_dir() else []
    if not files:
        sys.exit(f"no sessions in {ORCH_PROJECT}")
    return max(files, key=lambda p: p.stat().st_size)  # the orchestrator lives longest: the largest file


def parse_orch(path):
    """Line by line (the session file is large). A turn = a model reply with usage, unique by message.id (streaming
    writes one message several times). The turn label comes from the last user message: an agent notification
    (`<task-notification>` with `<task-id>`) -> the task of the attempt from attempts.jsonl, otherwise "user/other".
    The text of the messages is not printed or saved."""
    agent_task = {r.get("attempt"): str(r.get("task")) for r in read_jsonl(LIVE_DIR / "attempts.jsonl")}
    calls = {}  # message.id -> (label, notification, model, usage, timestamp)
    label, notified = GENERAL, False
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            msg = r.get("message") or {}
            if r.get("type") == "user":
                text = _user_text(msg.get("content"))
                if text is None:
                    continue
                m = NOTIFY_RE.search(text)
                if m:
                    aid = m.group(1)
                    label, notified = agent_task.get(aid, f"not tracked ({aid})"), True
                else:
                    label, notified = GENERAL, False
            elif r.get("type") == "assistant" and msg.get("usage") and msg.get("id"):
                calls[msg["id"]] = (label, notified, msg.get("model"), msg["usage"], r.get("timestamp") or "")
    return calls


def aggregate_orch(calls):
    """By task: turns, tokens by kind, sum in $ (by the prices of the turn's model; a model outside PRICES - no $)."""
    rows = {}
    for label, notified, model, u, ts in calls.values():
        label = GENERAL if label in LEGACY_GENERAL else label
        row = rows.setdefault(label, {"task": label, "notified": False, "turns": 0, "input_tokens": 0,
                                      "cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
                                      "cost_usd": 0.0, "unknown_model_turns": 0, "first": ts, "last": ts})
        if ts:
            row["first"] = min(row["first"] or ts, ts)
            row["last"] = max(row["last"] or ts, ts)
        row["notified"] = row["notified"] or notified
        row["turns"] += 1
        vals = (u.get("input_tokens", 0) or 0, u.get("cache_creation_input_tokens", 0) or 0,
                u.get("cache_read_input_tokens", 0) or 0, u.get("output_tokens", 0) or 0)
        row["input_tokens"] += vals[0]
        row["cache_creation_tokens"] += vals[1]
        row["cache_read_tokens"] += vals[2]
        row["output_tokens"] += vals[3]
        name = _price_name(model)
        if name is None:
            row["unknown_model_turns"] += 1
        else:
            p_in, p_cw, p_cr, p_out = PRICES[name]
            row["cost_usd"] += (vals[0] * p_in + vals[1] * p_cw + vals[2] * p_cr + vals[3] * p_out) / 1_000_000
    for row in rows.values():
        row["cost_usd"] = round(row["cost_usd"], 4)
    return list(rows.values())


def cmd_orch(a):
    path = pick_orch_session(a.session)
    out = aggregate_orch(parse_orch(path))
    write_jsonl(LIVE_DIR / "orch.jsonl", [dict(schema=SCHEMA, session=path.stem, computed=now_iso(), **r) for r in out])
    _print_orch(path.stem, out)


def _span(r):
    def cut(t):
        return t[:16].replace("T", " ") if t else "?"
    return f"{cut(r.get('first'))} - {cut(r.get('last'))}"


def _print_orch(stem, rows):
    print(f"orchestrator session {stem}: rows {len(rows)}")
    print("task | turns | period (first - last turn) | input | cache write | cache read | output | $")
    for r in sorted(rows, key=lambda r: -r["cost_usd"]):
        cost = f"{r['cost_usd']:.2f}" + (" (+n/a)" if r["unknown_model_turns"] else "")
        print(f"{r['task']} | {r['turns']} | {_span(r)} | {_fmt(r['input_tokens'])} | {_fmt(r['cache_creation_tokens'])} | "
              f"{_fmt(r['cache_read_tokens'])} | {_fmt(r['output_tokens'])} | {cost}")


def merge_orch_rows(rows):
    """Rows of orch.jsonl by task; the legacy "general" label is folded into GENERAL, so mixed records count as one."""
    merged = {}
    for r in rows:
        key = GENERAL if r.get("task") in LEGACY_GENERAL else r.get("task")
        m = merged.get(key)
        if m is None:
            merged[key] = dict(r, task=key)
            continue
        for k in ("turns", "input_tokens", "cache_creation_tokens", "cache_read_tokens", "output_tokens",
                  "cost_usd", "unknown_model_turns"):
            m[k] = (m.get(k) or 0) + (r.get(k) or 0)
        m["notified"] = bool(m.get("notified") or r.get("notified"))
        firsts = [x for x in (m.get("first"), r.get("first")) if x]
        lasts = [x for x in (m.get("last"), r.get("last")) if x]
        m["first"], m["last"] = (min(firsts) if firsts else ""), (max(lasts) if lasts else "")
    return list(merged.values())


def _orch_summary():
    """Line for report: orchestrator turns, $, turns by agent notifications. None - no data."""
    rows = merge_orch_rows(read_jsonl(LIVE_DIR / "orch.jsonl"))
    if not rows:
        return None
    turns = sum(r.get("turns", 0) for r in rows)
    cost = sum(r.get("cost_usd") or 0 for r in rows)
    by_agents = sum(r.get("turns", 0) for r in rows if r.get("notified"))
    unk = sum(r.get("unknown_model_turns", 0) for r in rows)
    extra = f" (no price, model outside table: {unk})" if unk else ""
    return f"orchestrator: turns {turns}, ${cost:.2f}, of which by agent notifications {by_agents} turns{extra}"


def cmd_report(a):
    paths = targets(a.file) if a.file else [LIVE_DIR / f for f in FILES]
    rows = []
    for p in paths:
        rows.extend(read_jsonl(p))
    by_cls = {}
    for r in rows:
        by_cls.setdefault(r.get("class", "?"), []).append(r)
    if not rows:
        print("no attempts")
        s = _orch_summary()
        if s:
            print(s)
        return
    for cls in sorted(by_cls):
        recs = sorted(by_cls[cls], key=lambda r: (r.get("started") or "", r.get("step", 0)))
        acc = [r["step"] for r in recs if r.get("outcome") == "accepted"]
        print(f"== {cls} ({len(recs)} att.), minimum accepted step: {min(acc) if acc else 'none'}")
        for r in recs:
            auto = r.get("auto") or {}
            viol = r.get("violations") or []
            print(f"  step {r['step']:>2} {r.get('model')} {r.get('effort')} | task {r.get('task')} | "
                  f"{r.get('outcome')} | red rounds {_n(r.get('rounds_red'))} | violations {len(viol)} | "
                  f"orchestrator findings {_n(r.get('orchestrator_findings'))} | "
                  f"new tokens {_fmt(_tokens(auto))} | cache read {_fmt(auto.get('cache_read_tokens'))} | "
                  f"thinking {_fmt(auto.get('thinking_tokens'))} | "
                  f"calls {_fmt(auto.get('tool_calls'))} | agent {r.get('attempt')}")
            peak = auto.get("peak_context_tokens")
            warn = " | context bloated" if peak is not None and peak > CONTEXT_WARN_TOKENS else ""
            print(f"      context at peak {_fmt(peak)}{warn}")
            print(f"      economy: {r.get('economy') or 'not recorded'}")
            pairs = r.get("checks") or []
            print("      checks: " + (" | ".join(f"{c.get('requirement')} => {c.get('evidence')}" for c in pairs)
                                      if pairs else "not recorded"))
            if r.get("escalate_reason"):
                print(f"      escalation: {r['escalate_reason']}")
            if r.get("override"):
                print(f"      override: {r['override']}")
        print()
    s = _orch_summary()
    if s:
        print(s)


def cmd_export(a):
    paths = targets(a.file) if a.file else [LIVE_DIR / f for f in FILES]
    fields = [k for k in RECORD_KEYS if k not in ("tests", "auto", "violations")]
    head = ["source"] + fields + ["tests_passed", "tests_failed", "violations_n", "violation_kinds"] + \
        [f"auto_{k}" for k in AUTO_KEYS] + ["auto_collected"]
    out = Path(a.csv)
    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        for p in paths:
            for r in read_jsonl(p):
                n += 1
                auto = r.get("auto") or {}
                tests = r.get("tests") or {}
                viol = r.get("violations") or []
                line = [p.stem]
                line += [json.dumps(r[k], ensure_ascii=False) if isinstance(r.get(k), (dict, list)) else r.get(k)
                         for k in fields]
                line += [tests.get("passed"), tests.get("failed"), len(viol),
                         ";".join(v.get("kind", "") for v in viol)]
                line += [auto.get(k) for k in AUTO_KEYS] + [auto.get("collected")]
                w.writerow(line)
    print(f"export: {n} rows -> {out}")


def cmd_snapshot(a):
    """Snapshot of the live files into docs/ladder/ for a commit (the orchestrator - at task merge). Atomic, byte-exact."""
    LADDER_DIR.mkdir(parents=True, exist_ok=True)
    done = []
    for name in FILES:
        src = LIVE_DIR / name
        if not src.is_file():
            continue
        dst = LADDER_DIR / name
        fd, tmp = tempfile.mkstemp(dir=str(LADDER_DIR), prefix=name + ".", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(src.read_bytes())
        os.replace(tmp, dst)
        done.append(name)
    print("snapshot: " + (", ".join(done) if done else "no live files"))


# ---------- hooks ----------

def _emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=True))  # ASCII: hook stdout on Windows may be cp1251


def _deny(reason):
    _emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                  "permissionDecisionReason": reason}})


HINT = ("Refused: this background launch has no `LADDER:` line in the prompt. The ladder check is on by default "
        "(ladder.enforce). Fix: add the first line of the prompt `LADDER: task=<N> class=<id> step=<1-15>` "
        "(example: `LADDER: task=12 class=docs step=1`) and launch with the model and effort of that step "
        "(step 1 is haiku low; the table of the 15 steps: docs/model-ladder.md in the orchestra-kit plugin). "
        "Foreground launches are not checked. To switch the check off for this project, add to .claude/orchestra.json: "
        "{\"ladder\": {\"enforce\": false}}.")


EXEMPT_TASK_HINT = ("The agent type is exempt from the ladder, but the prompt names a task number, so the launch is checked "
                    "like any other background agent. Add the line `LADDER: task=<N> class=<id> step=<1-15>` to the prompt, "
                    "with the step the ladder allows for that class, and launch with the model and effort of that step. "
                    "An exempt type with no task number in the prompt is not checked.")


def owner_override_reason(data):
    """Reason of the LADDER-OVERRIDE line in the OWNER's last message: None - no line. The line in the model's own
    Agent prompt does not count (the model can write it for itself); quotes and pasted text do not count either."""
    path = (data or {}).get("transcript_path")
    if not path:
        return None
    text, _ = _owner_state(path)
    if not text:
        return None
    m = OVERRIDE_RE.search(_unquoted(text))
    return m.group(1).strip() if m else None


def _prev_record(prompt):
    """The attempt record named by prev=<id> in the prompt, or None."""
    m = PREV_RE.search(prompt or "")
    if not m:
        return None
    _, rows, i = find_record(m.group(1))
    return rows[i] if rows is not None else None


def names_task(prompt):
    """True if the prompt names a task: a `LADDER:` line or a task number matched by ladder.task_ref_regex."""
    text = prompt or ""
    return "LADDER:" in text or TASK_REF_RE.search(text) is not None


def _is_checked(ti):
    """The launch is checked unless it is foreground (`run_in_background` is exactly False), a fork, or an exempt type.
    An exempt type is checked when its prompt names a task (names_task): the exemption is for helpers, not for work
    on a task (0.10.47). A missing `run_in_background` counts as background: Claude Code does not send the key in
    PreToolUse[Agent] (0.10.0 let every launch through when the key was absent, found by reading the hook's own input record)."""
    if ti.get("run_in_background") is False:
        return False
    kind = ti.get("subagent_type") or "general-purpose"
    if kind == "fork":  # kept unchecked for compatibility
        return False
    if kind in EXEMPT_TYPES:
        return names_task(ti.get("prompt"))
    return True


def _family(model):
    """Model family of the launch (`fable`, `opus`, `sonnet`, `haiku`) or None."""
    m = (model or "").lower()
    return next((f for f in MODEL_NAMES if f in m), None)


MIDTURN_RE = re.compile(r"^\s*(?:<system-reminder>\s*)?The user sent a new message while you were working:?(.*)$", re.S)


def _midturn_text(entry):
    """Text of a message the owner sent while the agent was working: the transcript records it as a queued command
    (type queue-operation, operation enqueue) or as a user line that starts with "The user sent a new message while
    you were working". None for anything else: a tool result, a sidechain, a notification, a line without that start."""
    if entry.get("isSidechain"):
        return None
    if entry.get("type") == "queue-operation":
        content = entry.get("content")
        text = content if entry.get("operation") == "enqueue" and isinstance(content, str) else None
    elif entry.get("type") == "user":
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list) and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            text = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
        else:
            text = None
        m = MIDTURN_RE.match(text) if text else None
        text = m.group(1) if m else None
    else:
        return None
    if not text:
        return None
    text = SYSTEM_REMINDER_RE.sub(" ", text).strip()
    if not text or text.startswith(("<task-notification", "<command-", "<local-command")):
        return None
    return text


def _owner_text(entry):
    """Text the owner typed in a transcript entry; None for a tool result, a sidechain, a meta line, a
    <task-notification> (not the owner) or a message with only a system reminder. A message the owner sent in the
    middle of a turn counts too (_midturn_text)."""
    if not _transcript.is_owner_prompt(entry):  # the shared rule: origin human, no summary, no system wrapper
        return _midturn_text(entry)
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    else:
        text = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    text = SYSTEM_REMINDER_RE.sub(" ", text).strip()
    if not text or text.startswith("<task-notification>"):
        return None
    return text


def _owner_state(path):
    """(text of the owner's last message, True if AskUserQuestion was answered after it). (None, False) when there is
    no transcript, no owner message, or a read error (fail-closed: the deny stays)."""
    try:
        entries = list(_transcript.iter_entries(_transcript.read_tail_lines(path)))
    except Exception:
        return None, False
    last, text = -1, None
    for i, entry in enumerate(entries):
        t = _owner_text(entry)
        if t is not None:
            last, text = i, t
    if text is None:
        return None, False
    later = entries[last + 1:]
    asked = set()
    for entry in later:
        for block in ((entry.get("message") or {}).get("content") or []):
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
                asked.add(block.get("id"))
    answered = any(isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in asked
                   for e in later for b in ((e.get("message") or {}).get("content") or []) if isinstance(e, dict))
    return text, answered


def _unquoted(text):
    """The owner's text without what is not their order: a pasted_content block, quote lines (`>`), and
    any text in quotes («», "", '', ``). The owner often pastes back a model's answer that names models."""
    text = PASTED_RE.sub(" ", text)
    text = QUOTE_LINE_RE.sub(" ", text)
    return QUOTED_RE.sub(" ", text)


def _explicit(data, model):
    """The owner's last message names the launch model (fable/opus/sonnet/haiku, any case, Russian forms too),
    outside quotes, pasted content and quote lines."""
    fam = _family(model)
    path = data.get("transcript_path")
    if not fam or not path:
        return False
    text, _ = _owner_state(path)
    if not text:
        return False
    low = _unquoted(text).lower()
    return any(re.search(rf"(?<!\w){re.escape(w)}", low) for w in MODEL_NAMES[fam])


def _owner_texts(path):
    """Texts of all the owner's messages in the transcript tail, in order (see _owner_text). [] on a read error."""
    try:
        entries = list(_transcript.iter_entries(_transcript.read_tail_lines(path)))
    except Exception:
        return []
    return [t for t in (_owner_text(e) for e in entries) if t is not None]


def _names_family(text, fam):
    low = _unquoted(text).lower()
    return any(re.search(rf"(?<!\w){re.escape(w)}", low) for w in MODEL_NAMES[fam])


def _order_quote(data, model, task):
    """The owner's explicit order for this launch, as a quote of their message (120 characters at most), or None.
    Two forms: the owner's LAST message names the launch model (as before); or ANY earlier owner message names the
    model and the task number of the LADDER line (e.g. "task 596 on opus" a few messages before the launch)."""
    fam = _family(model)
    path = (data or {}).get("transcript_path")
    if not fam or not path:
        return None
    texts = _owner_texts(path)
    if not texts:
        return None
    if _names_family(texts[-1], fam):
        return " ".join(texts[-1].split())[:120]
    num = re.compile(rf"(?<!\d){re.escape(str(task))}(?!\d)")
    for text in reversed(texts):
        if num.search(_unquoted(text)) and _names_family(text, fam):
            return " ".join(text.split())[:120]
    return None


def _owner_choice_ok(data, ti):
    """The owner chose `run as the user said` in AskUserQuestion: the prompt has `LADDER-OWNER-CHOICE: <20+ chars>`,
    the owner named this model, and an AskUserQuestion answer follows the owner's message."""
    m = CHOICE_RE.search(ti.get("prompt") or "")
    if not m or len(m.group(1).strip()) < OVERRIDE_MIN or not data.get("transcript_path"):
        return False
    text, answered = _owner_state(data.get("transcript_path"))
    return bool(text) and answered and _explicit(data, ti.get("model"))


def _refuse(data, model, reason):
    """A refusal of the model, effort, step or class start. With an explicit order of the owner and the
    switch on: `ask` where a permission window shows; otherwise deny with a request for AskUserQuestion."""
    if not (ASK_ON_ORDER and _explicit(data, model)):
        return _deny(reason)
    if data.get("permission_mode") in ASK_MODES:
        return _emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                      "permissionDecisionReason": f"{reason} The owner named model={model} in their last message: "
                      "this is their explicit order. Approve to run as they said, deny to cancel."}})
    return _deny(f"{reason} The owner named model={model} in their last message, so the order is explicit. "
                 "bypassPermissions shows no window for a hook `ask`: do not change the model yourself. Call "
                 "AskUserQuestion now with the options: \"run as the user said\", \"run the ladder step\" (the step "
                 "the ladder allows for that class), \"cancel\". If the owner picks \"run as the user said\", relaunch "
                 "with the same model and effort and add the line `LADDER-OWNER-CHOICE: <the owner's words, "
                 f"{OVERRIDE_MIN}+ characters>` to the prompt.")


def hook_pre(data):
    if not ENFORCE:
        return
    if data.get("agent_id") or data.get("tool_name") != "Agent":
        return
    ti = data.get("tool_input") or {}
    if not _is_checked(ti):
        return
    m = LADDER_RE.search(ti.get("prompt") or "")
    if not m:
        if (ti.get("subagent_type") or "general-purpose") in EXEMPT_TYPES:
            return _deny(EXEMPT_TASK_HINT)  # an exempt type that names a task is checked like any other launch
        return _deny(HINT)
    task, cls, step = m.group(1), m.group(2), int(m.group(3))
    classes = load_classes()
    if classes and cls not in classes:
        return _deny(f"Class {cls!r} is not in {_CFG.get('ladder.classes_file')}. Allowed: {', '.join(sorted(classes))}.")
    model, effort = ti.get("model"), ti.get("effort")
    # The owner picked `run as the user said` after AskUserQuestion. It lifts only the model, effort and
    # step checks (the pair, the step match, the class start). The class list and ladder.min_level stay in force.
    # An explicit order of the owner (see _order_quote) lifts the same checks without any question: the launch
    # runs, and hook_post writes the quote into the attempt as `override`.
    choice = _owner_choice_ok(data, ti)
    order = None if choice else _order_quote(data, model, m.group(1))
    lifted = choice or order is not None
    if not lifted:
        if not 1 <= step <= 15:
            return _refuse(data, model, f"step={step} is outside 1-15.")
        if not model or not effort:
            return _refuse(data, model, "Cannot launch an executor without explicit model and effort: the step is derived from them.")
        exp = step_of(model, effort)
        if exp is None:
            return _refuse(data, model, f"The pair model={model} effort={effort} is not one of the 15 ladder steps. "
                           "Models outside haiku, sonnet, opus (for example fable) have no ladder step. To allow such a "
                           "launch, the owner names the model in their own last message: the hook then answers `ask` "
                           "(default mode), or in bypassPermissions asks the owner a question first.")
        if exp != step:
            return _refuse(data, model, f"step={step} does not match model={model} effort={effort} (that is step {exp}). "
                           "Take the step from the model-ladder.md table or change the model/effort.")
    if cls in MIN_LEVEL and step < MIN_LEVEL[cls]:
        if lifted:
            return _deny(f"Class {cls} must be at step {MIN_LEVEL[cls]} or higher (project rule: ladder.min_level). "
                         "The owner's choice or order does not lift this rule.")
        return _refuse(data, model, f"Class {cls} must be at step {MIN_LEVEL[cls]} or higher (project rule: ladder.min_level).")
    if lifted:
        return  # the owner's choice or explicit order lifts the class start too
    start = CLASS_START.get(cls, 1)  # a class missing from ladder.class_start starts at step 1 (task 893)
    if step > start:
        prompt = ti.get("prompt") or ""
        prev = _prev_record(prompt)
        if prev and prev.get("class") == cls and prev.get("outcome") == "escalated":
            return
        reason = owner_override_reason(data)
        if reason is not None and len(reason) >= OVERRIDE_MIN:
            return
        how = (f"prev={PREV_RE.search(prompt).group(1)} is not an escalated attempt of class {cls}"
               if PREV_RE.search(prompt) else "no prev=<attempt-id> in the prompt")
        if reason is not None:
            how += f"; the LADDER-OVERRIDE reason is shorter than {OVERRIDE_MIN} characters"
        return _refuse(data, model, f"Class {cls} starts at step {start} (project rule: ladder.class_start); step {step} is above it "
                       f"and needs one of: (a) `prev=<attempt-id>` of an escalated attempt of this class in the prompt "
                       f"(the new step may be higher than that attempt); (b) the owner's override: the OWNER writes the line "
                       f"`LADDER-OVERRIDE: <reason of {OVERRIDE_MIN}+ characters>` in their own message in the chat. "
                       f"A line in the agent's task prompt does not count. Now: {how}. Or launch at step {start}. "
                       f"To switch the whole check off, the project sets {{\"ladder\": {{\"enforce\": false}}}} in .claude/orchestra.json.")


def _find_agent_id(obj):
    if isinstance(obj, dict):
        for k in ("agentId", "agent_id"):
            if isinstance(obj.get(k), str):
                return obj[k]
        for v in obj.values():
            r = _find_agent_id(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_agent_id(v)
            if r:
                return r
    elif isinstance(obj, str):
        m = re.search(r"agentId\W{1,6}([0-9a-f]{12,})", obj)
        if m:
            return m.group(1)
    return None


def hook_post(data):
    if data.get("agent_id") or data.get("tool_name") != "Agent":
        return
    ti = data.get("tool_input") or {}
    if not _is_checked(ti):
        return
    prompt = ti.get("prompt") or ""
    m = LADDER_RE.search(prompt)
    if not m:
        return
    aid = _find_agent_id(data.get("tool_response"))
    if not aid:
        return
    _, rows, _ = find_record(aid)
    if rows is not None:
        return
    prev = PREV_RE.search(prompt)
    rec = new_record(aid, m.group(1), m.group(2), int(m.group(3)), ti.get("model"), ti.get("effort"),
                     prev.group(1) if prev else None)
    order = _order_quote(data, ti.get("model"), m.group(1))
    reason = owner_override_reason(data)
    if order is not None:
        rec["override"] = f"owner order: {order}"
    elif reason is not None and len(reason) >= OVERRIDE_MIN:
        rec["override"] = reason
    append_record(LIVE_DIR / "attempts.jsonl", rec)


def close_command():
    """The close command as the stop block shows it. The project may have no `.claude/hooks/py.sh`,
    so the command names the plugin's run.sh by its absolute path."""
    return f'bash "{(HERE.parent / "run.sh").as_posix()}" ladder.py close'


def _board_row(aid):
    if not BOARD.is_file():
        return None
    for line in BOARD.read_text(encoding="utf-8").splitlines():
        if aid in line:
            return line
    return None


def hook_stop(data):
    if _config.stop_loop_skip("ladder.py", data) or data.get("agent_id"):
        return
    rows = _load_all()
    running = [r for r in rows if r.get("outcome") == "running"]
    if not running:
        return
    with journals_locked([LIVE_DIR / f for f in FILES]):
        for p in (LIVE_DIR / f for f in FILES):
            prows = read_jsonl(p)
            changed = False
            for r in prows:
                if r.get("outcome") == "running" and collect_one(r):
                    changed = True
            if changed:
                write_jsonl(p, prows)
    state_path = STATE_DIR / "ladder-stop-blocked.json"
    blocked = set(json.loads(state_path.read_text(encoding="utf-8"))) if state_path.is_file() else set()
    cands = []
    now = time.time()
    for r in running:
        aid = r["attempt"]
        if aid in blocked:
            continue
        t, meta = read_meta(aid)
        if not meta or not meta.get("finished") or live_background(t):
            continue  # not finished, or waiting on its own background work (0.10.56)
        row = _board_row(aid)
        if row is not None and BOARD_DONE_RE.search(row):
            cands.append(r)
        elif row is None and t is not None and now - t.with_name(f"agent-{aid}.meta.json").stat().st_mtime \
                > STOP_AGE_SEC:
            cands.append(r)
    if not cands:
        return
    blocked.update(r["attempt"] for r in cands)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(sorted(blocked), ensure_ascii=False), encoding="utf-8")
    lines = "; ".join(f"{r['attempt']} (task {r.get('task')}, step {r.get('step')})" for r in cands)
    _config.stop_block_mark("ladder.py", data)
    _emit({"decision": "block", "reason": (
        "Ladder: close the executor attempts, the agents have finished: " + lines +
        f". Command: `{close_command()} <agent> --outcome accepted|escalated --rounds N "
        "--violation kind:note --findings N --questions N --tests P/F --economy \"<one or two sentences: where the excess "
        "was and the measure, or \"no excess: why\">\" [--reason \"<criterion 1-5 and text>\"]`. "
        "No data - --outcome abandoned.")})


def run_hook(mode):
    """Fail-open: any error - silence, exit 0 (a hook must not break the session)."""
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8-sig', 'replace') or '{}')
        {"hook-pre": hook_pre, "hook-post": hook_post, "hook-stop": hook_stop}[mode](data)
    except Exception:
        return


# ---------- argument parsing ----------

def build_parser():
    p = argparse.ArgumentParser(prog="ladder.py", description="Model ladder accounting.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--attempt", required=True)
    s.add_argument("--task", required=True)
    s.add_argument("--class", dest="class_", required=True)
    s.add_argument("--step", type=int, required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--effort", required=True)
    s.add_argument("--prev")
    s.add_argument("--file")
    c = sub.add_parser("close")
    c.add_argument("attempt")
    c.add_argument("--outcome", required=True)
    c.add_argument("--rounds", type=int)
    c.add_argument("--violation", action="append")
    c.add_argument("--findings", type=int)
    c.add_argument("--questions", type=int)
    c.add_argument("--tests")
    c.add_argument("--reason")
    c.add_argument("--notes")
    c.add_argument("--economy")
    c.add_argument("--check", action="append")
    k = sub.add_parser("collect")
    k.add_argument("attempt", nargs="?")
    k.add_argument("--all-running", action="store_true")
    k.add_argument("--all", action="store_true")
    k.add_argument("--file")
    r = sub.add_parser("report")
    r.add_argument("--file")
    e = sub.add_parser("export")
    e.add_argument("--csv", required=True)
    e.add_argument("--file")
    sub.add_parser("snapshot")
    o = sub.add_parser("orch")
    o.add_argument("--session")
    for h in ("hook-pre", "hook-post", "hook-stop"):
        sub.add_parser(h)
    return p


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    a = build_parser().parse_args(argv)
    if a.cmd.startswith("hook-"):
        run_hook(a.cmd)
        return 0
    {"start": cmd_start, "close": cmd_close, "collect": cmd_collect, "report": cmd_report,
     "export": cmd_export, "snapshot": cmd_snapshot, "orch": cmd_orch}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
