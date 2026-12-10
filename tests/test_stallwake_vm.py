"""stallwake 0.10.41 on synthetic data: background work of an agent (open_background), jobs on the build machine
(vm.sh jobs output, thresholds, poll throttle, silent failure) and the text of the alarm.

Journals and the ladder journal are built in tmp_path, as in test_stallwake.py. No machine, no ssh: the poll
runs through a replaced subprocess.run.
"""
import json
import os
import subprocess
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
import config  # noqa: E402

SID = "sess-bg"
FOLDER = "proj-bg"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


class FakeCfg:
    """The real config with some keys replaced."""

    def __init__(self, **over):
        self._real = config.load()
        self._over = {k.replace("__", "."): v for k, v in over.items()}

    def get(self, key):
        return self._over[key] if key in self._over else self._real.get(key)

    def path(self, key):
        return self._real.path(key)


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


def add_attempt(env, attempt, task, ended=False):
    with (env["ladder"] / "attempts.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"attempt": attempt, "task": task, "outcome": "running", "ended": ended,
                            "started": iso(time.time() - 3600)}) + "\n")


def add_journal(env, attempt, age_min, records=None):
    path = env["folder"] / SID / "subagents" / f"agent-{attempt}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = records if records is not None else [{"type": "assistant"}]
    path.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    t = time.time() - age_min * 60
    os.utime(path, (t, t))
    return path


def bash_bg(toolu):
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": toolu, "name": "Bash", "input": {"command": "pytest", "run_in_background": True}}]}}


def bg_result(toolu, bid):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": toolu,
         "content": f"Command running in background with ID: {bid}. Output is being written to: x"}]}}


def notice(bid, toolu=None):
    body = f"<task-notification>\n<task-id>{bid}</task-id>\n"
    if toolu:
        body += f"<tool-use-id>{toolu}</tool-use-id>\n"
    return {"type": "user", "message": {"content": body + "<status>completed</status>\n</task-notification>"}}


def test_open_background_until_notice(tmp_path):
    j = tmp_path / "agent-x.jsonl"
    j.write_text("".join(json.dumps(r) + "\n" for r in [
        bash_bg("toolu_1"), bg_result("toolu_1", "b1")]), encoding="utf-8")
    assert stallwake.open_background(j) == 1
    with j.open("a", encoding="utf-8") as f:
        f.write(json.dumps(notice("b1", "toolu_1")) + "\n")
    assert stallwake.open_background(j) == 0


def test_taskstop_closes_background(tmp_path):
    j = tmp_path / "agent-y.jsonl"
    stop = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_9", "name": "TaskStop", "input": {"task_id": "b2"}}]}}
    j.write_text("".join(json.dumps(r) + "\n" for r in [
        bash_bg("toolu_2"), bg_result("toolu_2", "b2"), stop]), encoding="utf-8")
    assert stallwake.open_background(j) == 0


def test_monitor_open_until_its_notice(tmp_path):
    j = tmp_path / "agent-m.jsonl"
    mon = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_m", "name": "Monitor", "input": {"command": "tail"}}]}}
    j.write_text(json.dumps(mon) + "\n", encoding="utf-8")
    assert stallwake.open_background(j) == 1
    with j.open("a", encoding="utf-8") as f:
        f.write(json.dumps(notice("mon1", "toolu_m")) + "\n")
    assert stallwake.open_background(j) == 0


def test_foreground_bash_is_not_background(tmp_path):
    j = tmp_path / "agent-f.jsonl"
    fg = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_f", "name": "Bash", "input": {"command": "ls"}}]}}
    j.write_text(json.dumps(fg) + "\n", encoding="utf-8")
    assert stallwake.open_background(j) == 0


def test_silent_agent_waiting_background_is_not_alarmed_before_120(env):
    add_attempt(env, "bg1", 582)
    add_journal(env, "bg1", age_min=50, records=[bash_bg("toolu_b"), bg_result("toolu_b", "bz")])
    found = stallwake.scan(FakeCfg(), time.time(), {})
    assert found["silent"] == [] and found["unprocessed"] == []
    assert [r["attempt"] for r in found["background"]] == ["bg1"]


def test_silent_agent_waiting_background_alarmed_after_120(env):
    add_attempt(env, "bg2", 582)
    add_journal(env, "bg2", age_min=130, records=[bash_bg("toolu_c"), bg_result("toolu_c", "bw")])
    found = stallwake.scan(FakeCfg(), time.time(), {})
    assert [r["attempt"] for r in found["silent"]] == ["bg2"]


def test_ended_agent_waiting_background_is_not_unprocessed_before_120(env):
    add_attempt(env, "bg3", 582, ended=True)
    add_journal(env, "bg3", age_min=60, records=[bash_bg("toolu_d"), bg_result("toolu_d", "bq")])
    found = stallwake.scan(FakeCfg(), time.time(), {})
    assert found["unprocessed"] == []
    assert [r["attempt"] for r in found["background"]] == ["bg3"]


def test_ended_agent_waiting_background_over_120_is_unprocessed(env):
    add_attempt(env, "bg4", 582, ended=True)
    add_journal(env, "bg4", age_min=150, records=[bash_bg("toolu_e"), bg_result("toolu_e", "br")])
    found = stallwake.scan(FakeCfg(), time.time(), {})
    assert [r["attempt"] for r in found["unprocessed"]] == ["bg4"]


def test_background_list_written_to_state_without_alarm(env):
    add_attempt(env, "bg5", 582, ended=True)
    add_journal(env, "bg5", age_min=60, records=[bash_bg("toolu_g"), bg_result("toolu_g", "bt")])
    stallwake.main(time.time())
    assert env["calls"] == []
    state = json.loads(stallwake.STATE.read_text(encoding="utf-8"))
    assert [r["attempt"] for r in state["background"]] == ["bg5"]


def test_parse_jobs_and_missing_log_counts_age():
    text = ("JOB ws=task582 pid=11396 age_min=75 log_idle_min=-1\r\n"
            "JOB ws=other pid=20 age_min=5 log_idle_min=2\n"
            "no our processes\n")
    jobs = stallwake.parse_jobs(text)
    assert jobs[0] == {"ws": "task582", "pid": 11396, "age_min": 75, "log_idle_min": 75}
    assert jobs[1]["log_idle_min"] == 2
    assert stallwake.hung_jobs(FakeCfg(), jobs) == [jobs[0]]


def test_hung_needs_both_age_and_idle_thresholds():
    cfg = FakeCfg()
    jobs = [{"ws": "a", "pid": 1, "age_min": 61, "log_idle_min": 10},   # old, log fresh: busy
            {"ws": "b", "pid": 2, "age_min": 30, "log_idle_min": 45},   # young: not yet
            {"ws": "c", "pid": 3, "age_min": 90, "log_idle_min": 31}]   # old and silent: hung
    assert [j["ws"] for j in stallwake.hung_jobs(cfg, jobs)] == ["c"]


def test_vm_poll_is_throttled_and_failure_is_silent(monkeypatch):
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

    monkeypatch.setattr(stallwake.subprocess, "run", fake_run)
    cfg = FakeCfg(stallwake__vm_script="/synthetic/vm.sh", stallwake__vm_machines=["dev04"])
    state = {}
    assert stallwake.vm_jobs(cfg, 1000.0, state) == []
    assert stallwake.vm_jobs(cfg, 1000.0 + 5 * 60, state) == []  # inside vm_poll_minutes: no second call
    assert len(calls) == 1
    assert calls[0] == ["bash", "/synthetic/vm.sh", "jobs"]
    stallwake.vm_jobs(cfg, 1000.0 + 11 * 60, state)
    assert len(calls) == 2


def test_no_vm_script_means_no_call(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no call expected")

    monkeypatch.setattr(stallwake.subprocess, "run", boom)
    assert stallwake.vm_jobs(FakeCfg(), 1000.0, {}) == []


def test_hung_job_alarm_goes_to_open_orchestrator(env, monkeypatch):
    out = "JOB ws=task582 pid=11396 age_min=75 log_idle_min=-1\n"

    class Res:
        returncode = 0
        stdout = out

    monkeypatch.setattr(stallwake.subprocess, "run", lambda *a, **k: Res())
    monkeypatch.setattr(stallwake, "_CFG", FakeCfg(stallwake__vm_script="/synthetic/vm.sh", stallwake__vm_machines=["dev04"]))
    stallwake.main(time.time())
    assert len(env["calls"]) == 1
    names, prompt = env["calls"][0]
    assert names == ["orchestrator"]
    assert "hung on VM: dev04 ws task582 pid 11396 job 75 min, log idle 75 min" in prompt
    alerts = (env["tmp"] / "alerts.log").read_text(encoding="utf-8")
    assert "STALL" in alerts and "hung on VM" in alerts
