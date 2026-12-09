"""stallwake.py on synthetic journals: silent agents, finished but not processed agents, the alarm throttle, the limit guard.

All journals are built in tmp_path (the ladder journal via LADDER_LIVE, the project folder via limitwake.PROJECTS).
No session, no claude call: the wake-up is replaced by a recorder.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks" / "impl"))

import stallwake  # noqa: E402
import limitwake  # noqa: E402
import transcript  # noqa: E402

SID = "sess-1"
FOLDER = "proj-folder"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


@pytest.fixture
def env(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    folder = projects / FOLDER
    ladder = tmp_path / "ladder"
    ladder.mkdir()
    monkeypatch.setenv("LADDER_LIVE", str(ladder))
    monkeypatch.setattr(transcript, "PROJECTS_DIR", projects)
    monkeypatch.setattr(limitwake, "PROJECTS", projects)
    monkeypatch.setattr(limitwake, "PROJECT_FOLDER", FOLDER)
    monkeypatch.setattr(limitwake, "STATE", tmp_path / "limits.json")
    monkeypatch.setattr(limitwake, "LOG", tmp_path / "run.log")
    monkeypatch.setattr(limitwake, "ALERTS", tmp_path / "alerts.log")
    monkeypatch.setattr(limitwake, "session_names", lambda: {SID: "orchestrator"})
    monkeypatch.setattr(stallwake, "ENABLED", True)
    monkeypatch.setattr(stallwake, "STATE", tmp_path / "stallwake.json")
    monkeypatch.setattr(stallwake, "ALERTS", tmp_path / "alerts.log")
    calls = []
    monkeypatch.setattr(limitwake, "wake", lambda label, names, prompt=None: (calls.append((names, prompt)) or (True, "ok")))
    return {"folder": folder, "ladder": ladder, "tmp": tmp_path, "calls": calls}


def cfg():
    import config
    return config.load()


def add_attempt(env, attempt, task, outcome="running", ended=False):
    with (env["ladder"] / "attempts.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"attempt": attempt, "task": task, "outcome": outcome, "ended": ended,
                            "started": iso(time.time() - 3600)}) + "\n")


def add_journal(env, attempt, age_min):
    path = env["folder"] / SID / "subagents" / f"agent-{attempt}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "assistant"}) + "\n", encoding="utf-8")
    t = time.time() - age_min * 60
    os.utime(path, (t, t))
    return path


def add_main(env, records):
    main = env["folder"] / f"{SID}.jsonl"
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def send(attempt, ts):
    return {"timestamp": iso(ts), "message": {"content": [
        {"type": "tool_use", "name": "SendMessage", "input": {"to": attempt, "message": "report received"}}]}}


def test_silent_agent_after_threshold(env):
    add_attempt(env, "a1", 582)
    add_journal(env, "a1", age_min=50)
    found = stallwake.scan(cfg(), time.time())
    assert [r["attempt"] for r in found["silent"]] == ["a1"]
    assert found["unprocessed"] == []


def test_fresh_agent_is_not_silent(env):
    add_attempt(env, "a2", 582)
    add_journal(env, "a2", age_min=5)
    found = stallwake.scan(cfg(), time.time())
    assert found["silent"] == [] and found["unprocessed"] == []


def test_finished_agent_without_sendmessage_is_unprocessed(env):
    add_attempt(env, "a3", 356, ended=True)
    add_journal(env, "a3", age_min=10)
    add_main(env, [{"timestamp": iso(time.time() - 60), "message": {"content": [{"type": "text", "text": "hi"}]}}])
    found = stallwake.scan(cfg(), time.time())
    assert [r["attempt"] for r in found["unprocessed"]] == ["a3"]


def test_finished_agent_with_sendmessage_after_end_is_processed(env):
    add_attempt(env, "a4", 502, ended=True)
    journal = add_journal(env, "a4", age_min=10)
    add_main(env, [send("a4", journal.stat().st_mtime + 30)])
    found = stallwake.scan(cfg(), time.time())
    assert found["unprocessed"] == []


def test_sendmessage_before_end_does_not_count(env):
    add_attempt(env, "a5", 551, ended=True)
    journal = add_journal(env, "a5", age_min=10)
    add_main(env, [send("a5", journal.stat().st_mtime - 600)])
    found = stallwake.scan(cfg(), time.time())
    assert [r["attempt"] for r in found["unprocessed"]] == ["a5"]


def test_closed_attempt_is_ignored(env):
    add_attempt(env, "a6", 551, outcome="accepted", ended=True)
    add_journal(env, "a6", age_min=90)
    found = stallwake.scan(cfg(), time.time())
    assert found["silent"] == [] and found["unprocessed"] == []


def test_other_project_journal_is_not_read(env):
    add_attempt(env, "a7", 9)
    other = env["tmp"] / "projects" / "other-folder" / SID / "subagents" / "agent-a7.jsonl"
    other.parent.mkdir(parents=True)
    other.write_text("{}\n", encoding="utf-8")
    os.utime(other, (time.time() - 3000, time.time() - 3000))
    found = stallwake.scan(cfg(), time.time())
    assert found["silent"] == []


def test_alarm_once_per_window(env):
    add_attempt(env, "a8", 582)
    add_journal(env, "a8", age_min=50)
    now = time.time()
    assert stallwake.main(now) == 0
    assert stallwake.main(now + 10 * 60) == 0  # inside 30 min: no second wake-up
    assert len(env["calls"]) == 1
    assert stallwake.main(now + 31 * 60) == 0
    assert len(env["calls"]) == 2
    lines = (env["tmp"] / "alerts.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and "a8 task 582" in lines[0]


def test_alarm_names_only_the_orchestrator_session(env):
    add_attempt(env, "a9", 582)
    add_journal(env, "a9", age_min=50)
    stallwake.main(time.time())
    names, prompt = env["calls"][0]
    assert names == ["orchestrator"]
    assert "Watcher: silent: a9 task 582" in prompt


def test_no_wake_while_on_limit(env):
    add_attempt(env, "b1", 582)
    add_journal(env, "b1", age_min=50)
    (env["tmp"] / "limits.json").write_text(json.dumps({"stuck": [{"session": SID}]}), encoding="utf-8")
    stallwake.main(time.time())
    assert env["calls"] == []
    assert "STALL" in (env["tmp"] / "alerts.log").read_text(encoding="utf-8")


def test_disabled_reads_nothing(env, monkeypatch):
    monkeypatch.setattr(stallwake, "ENABLED", False)
    add_attempt(env, "c1", 582)
    add_journal(env, "c1", age_min=50)
    assert stallwake.main(time.time()) == 0
    assert env["calls"] == [] and not (env["tmp"] / "alerts.log").exists()


def test_text_is_sanitized():
    found = {"silent": [{"attempt": 'a"b', "task": 1, "session": None, "minutes": 50}], "unprocessed": []}
    text = stallwake.describe(found)
    assert '"' not in text and "{" not in text
