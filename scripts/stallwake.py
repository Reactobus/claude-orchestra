"""Stall watch over the orchestrator's agents (see docs/run-queue.md, "Stall wake-up").

Called by the permanent queue watcher (`lockq.sh watchd`) once a minute, after limitwake.py. Off by default
(`stallwake.enabled`). Lists, from the ladder journal (`<state_dir>/ladder/attempts.jsonl`) and the agent journals
(`<project folder>/<session>/subagents/agent-<id>.jsonl`, this project's sessions only):

- silent: the attempt is running, the agent has not ended, and its journal has not changed for `stallwake.silent_minutes`;
- not processed: the agent has ended its turn, the attempt is still open, and the orchestrator has not sent the agent a
  SendMessage after the agent's last journal write;
- hung on VM (0.10.41): a job on the build machine (`vm.sh jobs`, one SSH call, polled at most every
  `stallwake.vm_poll_minutes`) older than `stallwake.vm_job_minutes` whose log (`<ws>\\output`) has not changed for
  `stallwake.vm_log_minutes`. Only if `stallwake.vm_script` is set; a machine that does not answer is skipped silently;
- waiting background (0.10.41, no alarm): the agent has a background Bash or Monitor still open (started, and no
  completion notice or TaskStop in its journal). Such an agent is not silent or unprocessed until it has waited
  `stallwake.background_minutes`; the list is written to the state file only.

If silent, unprocessed or hung is not empty and the last alarm is at least `stallwake.alarm_minutes` old: one line in
alerts.log and a short `claude -p` call (tools ListAgents and SendMessage only) that makes the orchestrator session send
itself the alarm text. No wake-up while the account is on a usage limit (limitwake state has stopped sessions): the line
is still written. Reads only; the state file is `<state_dir>/stallwake.json`. Fail-open: any error ends the run silently.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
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
VM_TIMEOUT_S = 20
JOB_RE = re.compile(r"^JOB ws=(\S+) pid=(\d+) age_min=(-?\d+) log_idle_min=(-?\d+)\s*$", re.M)
BG_START_RE = re.compile(r"(?:running in background with ID: |moved to the background \(ID: )([A-Za-z0-9_-]+)")  # 0.10.58: + moved on timeout
TASK_ID_RE = re.compile(r"<task-id>([A-Za-z0-9_-]+)</task-id>")
TOOL_USE_ID_RE = re.compile(r"<tool-use-id>([A-Za-z0-9_]+)</tool-use-id>")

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


def _text_of(content) -> str:
    """Plain text of a message content (a string, or a list of text / tool_result blocks)."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            parts.append(_text_of(block.get("text") or block.get("content")))
    return "\n".join(parts)


def open_background(journal: Path | None) -> int:
    """Number of background tasks the agent started and has not seen finish: a Bash call with run_in_background, or a
    Monitor call, with no completion notice (`<task-notification>` with the task-id or the tool-use-id) and no TaskStop
    of it. One pass over the whole journal; lines are prefiltered by keyword."""
    if journal is None or not journal.is_file():
        return 0
    open_keys: set[str] = set()
    bid_of: dict[str, str] = {}  # tool-use id -> background id (from the start result)
    with journal.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if "background" not in line and "Monitor" not in line and "TaskStop" not in line \
                    and "task-notification" not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            content = (rec.get("message") or {}).get("content") if isinstance(rec, dict) else None
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind == "tool_use":
                    name = block.get("name")
                    inp = block.get("input") or {}
                    if (name == "Bash" and inp.get("run_in_background")) or name == "Monitor":
                        open_keys.add(f"tool:{block.get('id')}")
                    elif name == "TaskStop":
                        open_keys.discard(str(inp.get("task_id") or inp.get("shell_id") or ""))
                elif kind == "tool_result":
                    m = BG_START_RE.search(_text_of(block.get("content")))
                    if m:
                        tid = str(block.get("tool_use_id") or "")
                        open_keys.discard(f"tool:{tid}")
                        bid_of[tid] = m.group(1)
                        open_keys.add(m.group(1))
                else:
                    text = _text_of(block.get("text") or block.get("content"))
                    for m in TASK_ID_RE.finditer(text):
                        open_keys.discard(m.group(1))
                    for m in TOOL_USE_ID_RE.finditer(text):
                        tid = m.group(1)
                        open_keys.discard(f"tool:{tid}")
                        if tid in bid_of:
                            open_keys.discard(bid_of[tid])
    return len(open_keys)


def parse_jobs(text: str) -> list[dict]:
    """JOB lines of `vm.sh jobs`: {ws, pid, age_min, log_idle_min}. A job without a log (-1) counts its age as idle."""
    out = []
    for m in JOB_RE.finditer(text or ""):
        age, idle = int(m.group(3)), int(m.group(4))
        out.append({"ws": m.group(1), "pid": int(m.group(2)), "age_min": age,
                    "log_idle_min": idle if idle >= 0 else age})
    return out


def vm_jobs(cfg, now: float, state: dict) -> list[dict]:
    """Jobs on the build machines from `vm.sh jobs` (one call per machine in stallwake.vm_machines, VM=<name>), polled at
    most every `stallwake.vm_poll_minutes`; the answer is kept in `state` (main writes the state file). No script
    configured: an empty list. A machine that does not answer contributes nothing and raises no alarm."""
    script = str(cfg.get("stallwake.vm_script") or "")
    if not script:
        return []
    every_s = float(cfg.get("stallwake.vm_poll_minutes")) * 60
    if now - float(state.get("vm_checked", 0)) < every_s:
        return list(state.get("vm_jobs") or [])
    state["vm_checked"] = now
    repo = str(cfg.get("stallwake.vm_repo") or "")
    jobs: list[dict] = []
    for machine in [str(m) for m in (cfg.get("stallwake.vm_machines") or [])]:
        env = dict(os.environ)
        env["VM"] = machine
        if repo:
            env["CLAUDE_PROJECT_DIR"] = repo  # vm.sh reads output/orchestrator/compute.json from there
        try:
            res = subprocess.run(["bash", script, "jobs"], capture_output=True, text=True, timeout=VM_TIMEOUT_S,
                                 env=env, encoding="utf-8", errors="replace")
            if res.returncode == 0:
                jobs.extend(dict(j, machine=machine) for j in parse_jobs(res.stdout))
        except (OSError, subprocess.SubprocessError):
            pass
    state["vm_jobs"] = jobs
    return jobs


def hung_jobs(cfg, jobs: list[dict]) -> list[dict]:
    """Jobs older than stallwake.vm_job_minutes whose log has not changed for stallwake.vm_log_minutes."""
    job_min = float(cfg.get("stallwake.vm_job_minutes"))
    log_min = float(cfg.get("stallwake.vm_log_minutes"))
    return [j for j in jobs if j["age_min"] >= job_min and j["log_idle_min"] >= log_min]


def scan(cfg, now: float, state: dict | None = None) -> dict:
    """{"silent", "unprocessed", "vm", "background"} lists. Rows of silent, unprocessed and background: attempt, task,
    session (sid or None), minutes; background rows also bg (open background tasks). An attempt whose agent journal is
    outside this project's folder is not listed (the scope of limitwake). `state` keeps the VM poll cache."""
    state = {} if state is None else state
    silent_min = float(cfg.get("stallwake.silent_minutes"))
    bg_min = float(cfg.get("stallwake.background_minutes"))
    out = {"silent": [], "unprocessed": [], "vm": hung_jobs(cfg, vm_jobs(cfg, now, state)), "background": []}
    for attempt, row in agent_watch.attempt_rows(cfg).items():
        if row.get("outcome") != "running":
            continue
        journal = transcript.find_subagent_transcript(attempt)
        if journal is not None and journal.parent.parent.parent.name.lower() != limitwake.PROJECT_FOLDER:
            continue
        sid = journal.parent.parent.name if journal is not None else None
        item = {"attempt": attempt, "task": row.get("task"), "session": sid}
        bg = open_background(journal)
        if row.get("ended"):  # the agent has finished its turn: was it processed (SendMessage after its last write)?
            if not after_compact.finished_unprocessed(row):
                continue
            since = journal.stat().st_mtime if journal is not None else 0.0
            main = journal.parent.parent.parent / f"{sid}.jsonl" if journal is not None else None
            if main is not None and sent_message_after(main, attempt, since):
                continue
            item["minutes"] = (now - since) / 60 if since else None
            if bg and (item["minutes"] is None or item["minutes"] < bg_min):
                out["background"].append(dict(item, bg=bg))  # waiting on its own background work: no alarm
                continue
            out["unprocessed"].append(item)
            continue
        idle = agent_watch.idle_minutes(attempt, row, now)
        if idle is not None and idle >= silent_min:
            if bg and idle < bg_min:
                out["background"].append(dict(item, minutes=idle, bg=bg))
                continue
            item["minutes"] = idle
            out["silent"].append(item)
    return out


def describe(found: dict) -> str:
    silent = ", ".join(f"{r['attempt']} task {r['task']} {int(r['minutes'] or 0)} min" for r in found["silent"])
    unproc = ", ".join(f"{r['attempt']} task {r['task']}" for r in found["unprocessed"])
    vm = ", ".join(f"{j.get('machine', '')} ws {j['ws']} pid {j['pid']} job {j['age_min']} min, log idle {j['log_idle_min']} min"
                   for j in found.get("vm") or [])
    text = f"silent: {silent or 'none'}; not processed: {unproc or 'none'}"
    if vm:
        text += f"; hung on VM: {vm}"
    return SAFE_TEXT_RE.sub("_", text + ". Sort it out.")


def _limited() -> bool:
    try:
        return bool(json.loads(limitwake.STATE.read_text(encoding="utf-8")).get("stuck"))
    except (OSError, ValueError, AttributeError):
        return False


def _save(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def main(now: float | None = None) -> int:
    if not ENABLED:  # stallwake.enabled is false (default): nothing is read or written
        return 0
    now = time.time() if now is None else now
    try:
        state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    except (OSError, ValueError):
        state = {}
    found = scan(_CFG, now, state)
    state["background"] = [{"attempt": r["attempt"], "task": r["task"], "bg": r["bg"],
                            "minutes": round(r["minutes"] or 0)} for r in found["background"]]
    if not found["silent"] and not found["unprocessed"] and not found["vm"]:
        _save(state)
        return 0
    alarm_s = float(_CFG.get("stallwake.alarm_minutes")) * 60
    if now - float(state.get("last_alarm", 0)) < alarm_s:  # at most one alarm per alarm_minutes
        _save(state)
        return 0
    text = describe(found)
    stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    with ALERTS.open("a", encoding="utf-8") as f:
        f.write(f"{stamp} STALL {text}\n")
    sids = sorted({r["session"] for r in found["silent"] + found["unprocessed"] if r["session"]})
    names_by_sid = limitwake.session_names()
    names = sorted({names_by_sid[s] for s in sids if s in names_by_sid})
    if not names and found["vm"]:  # a VM job has no session of its own: every open orchestrator session
        names = sorted(set(names_by_sid.values()))
    if not names:
        limitwake.log(f"stall: no open orchestrator session to wake: {text}")
    elif _limited():
        limitwake.log(f"stall: account on a usage limit, wake-up skipped: {text}")
    else:
        ok, tail = limitwake.wake("", names, STALL_PROMPT.replace("{text}", text))
        limitwake.log(f"stall: alarm sent to {', '.join(names)}: {tail}" if ok else f"stall: wake-up failed: {tail}")
    state["last_alarm"] = now
    _save(state)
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
