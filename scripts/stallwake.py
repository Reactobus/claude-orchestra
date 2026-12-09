"""Stall watch over the orchestrator's agents (see docs/run-queue.md, "Stall wake-up").

Called by the permanent queue watcher (`lockq.sh watchd`) once a minute, after limitwake.py. Off by default
(`stallwake.enabled`). Two lists, from the ladder journal (`<state_dir>/ladder/attempts.jsonl`) and the agent journals
(`<project folder>/<session>/subagents/agent-<id>.jsonl`, this project's sessions only):

- silent: the attempt is running, the agent has not ended, and its journal has not changed for `stallwake.silent_minutes`;
- not processed: the agent has ended its turn, the attempt is still open, and the orchestrator has not sent the agent a
  SendMessage after the agent's last journal write.

If either list is not empty and the last alarm is at least `stallwake.alarm_minutes` old: one line in alerts.log and a
short `claude -p` call (tools ListAgents and SendMessage only) that makes the orchestrator session send itself the
alarm text. No wake-up while the account is on a usage limit (limitwake state has stopped sessions): the line is still
written. Reads only; the state file is `<state_dir>/stallwake.json`. Fail-open: any error ends the run silently.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks" / "impl"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import load as _load_cfg  # noqa: E402
import agent_watch  # noqa: E402
import after_compact  # noqa: E402  (finished_unprocessed: the same test as the after-compaction block)
import limitwake  # noqa: E402  (session names, project folder, wake-up call, log and alerts paths)
import transcript  # noqa: E402

_CFG = _load_cfg()
ENABLED = bool(_CFG.get("stallwake.enabled"))
STATE = _CFG.path("paths.state_dir") / "stallwake.json"
ALERTS = limitwake.ALERTS
SAFE_TEXT_RE = re.compile(r"[^A-Za-z0-9 ._,:()\-]")

STALL_PROMPT = (
    "You are an alarm from the queue watcher. Send through SendMessage ONLY to the sessions whose names are in this "
    "JSON list: {names}. To each, exactly this text: \"Watcher: {text}\". Write to no other session. Do nothing else; "
    "at the end list in one line whom you sent it to."
)


def _iso_ts(raw) -> float | None:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def sent_message_after(main: Path, attempt: str, since: float) -> bool:
    """True if the main session journal has a SendMessage tool call with an input value equal to the attempt id,
    written at or after `since` (epoch seconds). Only the journal tail is read."""
    if not main.is_file():
        return False
    for line in limitwake.tail_lines(main, nbytes=1 << 20):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        ts = _iso_ts(rec.get("timestamp")) if isinstance(rec, dict) else None
        if ts is None or ts < since:
            continue
        for block in ((rec.get("message") or {}).get("content") or []):
            if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "SendMessage":
                continue
            if attempt in (str(v) for v in (block.get("input") or {}).values()):
                return True
    return False


def scan(cfg, now: float) -> dict:
    """{"silent": [...], "unprocessed": [...]}: rows with attempt, task, session (sid or None), minutes.
    An attempt whose agent journal is outside this project's folder is not listed (the scope of limitwake)."""
    silent_min = float(cfg.get("stallwake.silent_minutes"))
    out = {"silent": [], "unprocessed": []}
    for attempt, row in agent_watch.attempt_rows(cfg).items():
        if row.get("outcome") != "running":
            continue
        journal = transcript.find_subagent_transcript(attempt)
        if journal is not None and journal.parent.parent.parent.name.lower() != limitwake.PROJECT_FOLDER:
            continue
        sid = journal.parent.parent.name if journal is not None else None
        item = {"attempt": attempt, "task": row.get("task"), "session": sid}
        if row.get("ended"):  # the agent has finished its turn: was it processed (SendMessage after its last write)?
            if not after_compact.finished_unprocessed(row):
                continue
            since = journal.stat().st_mtime if journal is not None else 0.0
            main = journal.parent.parent.parent / f"{sid}.jsonl" if journal is not None else None
            if main is not None and sent_message_after(main, attempt, since):
                continue
            item["minutes"] = (now - since) / 60 if since else None
            out["unprocessed"].append(item)
            continue
        idle = agent_watch.idle_minutes(attempt, row, now)
        if idle is not None and idle >= silent_min:
            item["minutes"] = idle
            out["silent"].append(item)
    return out


def describe(found: dict) -> str:
    silent = ", ".join(f"{r['attempt']} task {r['task']} {int(r['minutes'] or 0)} min" for r in found["silent"])
    unproc = ", ".join(f"{r['attempt']} task {r['task']}" for r in found["unprocessed"])
    text = f"silent: {silent or 'none'}; not processed: {unproc or 'none'}. Sort it out."
    return SAFE_TEXT_RE.sub("_", text)


def _limited() -> bool:
    try:
        return bool(json.loads(limitwake.STATE.read_text(encoding="utf-8")).get("stuck"))
    except (OSError, ValueError, AttributeError):
        return False


def main(now: float | None = None) -> int:
    if not ENABLED:  # stallwake.enabled is false (default): nothing is read or written
        return 0
    now = time.time() if now is None else now
    try:
        state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    except (OSError, ValueError):
        state = {}
    found = scan(_CFG, now)
    if not found["silent"] and not found["unprocessed"]:
        return 0
    alarm_s = float(_CFG.get("stallwake.alarm_minutes")) * 60
    if now - float(state.get("last_alarm", 0)) < alarm_s:  # at most one alarm per alarm_minutes
        return 0
    text = describe(found)
    stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    with ALERTS.open("a", encoding="utf-8") as f:
        f.write(f"{stamp} STALL {text}\n")
    sids = sorted({r["session"] for r in found["silent"] + found["unprocessed"] if r["session"]})
    names_by_sid = limitwake.session_names()
    names = sorted({names_by_sid[s] for s in sids if s in names_by_sid})
    if not names:
        limitwake.log(f"stall: no open orchestrator session to wake: {text}")
    elif _limited():
        limitwake.log(f"stall: account on a usage limit, wake-up skipped: {text}")
    else:
        ok, tail = limitwake.wake("", names, STALL_PROMPT.replace("{text}", text))
        limitwake.log(f"stall: alarm sent to {', '.join(names)}: {tail}" if ok else f"stall: wake-up failed: {tail}")
    state["last_alarm"] = now
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # the watcher sends this to /dev/null: the cause must reach the log
        try:
            limitwake.log(f"stall error: {e!r}", alert=True)
        except OSError:
            pass
        sys.exit(1)
