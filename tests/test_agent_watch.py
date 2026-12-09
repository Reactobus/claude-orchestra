"""Tests for hooks/impl/agent_watch.py (0.10.37): silent, running too long and bloated agents.

Synthetic data in a temporary folder: the ladder journal (attempts.jsonl, LADDER_LIVE), the agent journal
(agent-<id>.jsonl with usage; mtime set by hand) and the state folder (CLAUDE_PLUGIN_DATA).
"""

import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMPL = ROOT / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import config  # noqa: E402
import transcript  # noqa: E402

watch = importlib.util.module_from_spec(importlib.util.spec_from_file_location("agent_watch", IMPL / "agent_watch.py"))
watch.__spec__.loader.exec_module(watch)

NOW = time.time()  # real time: the hook subprocess reads the clock itself


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@pytest.fixture
def env(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "orchestra.json").write_text("{}", encoding="utf-8")
    (project / "output" / "orchestrator").mkdir(parents=True)
    plugin_data = tmp_path / "plugin-data"
    ladder = tmp_path / "ladder" / "attempts.jsonl"
    ladder.parent.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(plugin_data))
    monkeypatch.setenv("LADDER_LIVE", str(ladder.parent))
    monkeypatch.setattr(transcript, "PROJECTS_DIR", tmp_path / "projects")
    return {"project": project, "ladder": ladder, "tmp": tmp_path}


def _attempt(env, attempt: str, task: str, started_ago_h: float, ended: bool = False, outcome: str = "running"):
    row = {"schema": 1, "attempt": attempt, "task": task, "class": "hooks", "step": 3, "model": "sonnet",
           "effort": "high", "started": _iso(NOW - started_ago_h * 3600),
           "ended": _iso(NOW - 60) if ended else None, "outcome": outcome}
    with env["ladder"].open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _journal(env, attempt: str, idle_min: float, ctx: int | None = None) -> Path:
    path = env["tmp"] / "projects" / "proj" / "sess" / "subagents" / f"agent-{attempt}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "user", "message": {"role": "user", "content": "start"}}]
    if ctx is not None:
        rows.append({"type": "assistant", "message": {"id": "m1", "usage": {
            "input_tokens": 2, "cache_read_input_tokens": ctx - 2, "cache_creation_input_tokens": 0,
            "output_tokens": 50}}})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    os.utime(path, (NOW - idle_min * 60, NOW - idle_min * 60))
    return path


def _cfg(env):
    return config.load(env["project"])


def test_silent_agent_gets_line_and_alert(env):
    _attempt(env, "a1", "554", started_ago_h=0.5)
    _journal(env, "a1", idle_min=75)
    lines = watch.emit_lines(_cfg(env), NOW)
    assert lines == ["AGENT CHECK: a1 task 554: silent 75 min - stop it and hand the part to a new agent"]
    alerts = (env["project"] / "output" / "orchestrator" / "alerts.log").read_text(encoding="utf-8")
    assert "AGENT SILENT 75 min: a1 task 554" in alerts


def test_agent_quiet_under_threshold_is_silent(env):
    _attempt(env, "a2", "554", started_ago_h=0.5)
    _journal(env, "a2", idle_min=59)
    assert watch.emit_lines(_cfg(env), NOW) == []


def test_context_line_without_silent_line_and_without_alert(env):
    _attempt(env, "a3", "554", started_ago_h=0.5)
    _journal(env, "a3", idle_min=10, ctx=280_000)
    lines = watch.emit_lines(_cfg(env), NOW)
    assert lines == ["AGENT CHECK: a3 task 554: context 280k - stop it and hand the part to a new agent"]
    assert not (env["project"] / "output" / "orchestrator" / "alerts.log").exists()


def test_running_too_long_without_end(env):
    _attempt(env, "a4", "554", started_ago_h=4.2)
    _journal(env, "a4", idle_min=1)
    lines = watch.emit_lines(_cfg(env), NOW)
    assert lines == ["AGENT CHECK: a4 task 554: running 4.2 h - stop it and hand the part to a new agent"]


def test_three_conditions_in_one_line(env):
    _attempt(env, "a5", "554", started_ago_h=4.2)
    _journal(env, "a5", idle_min=75, ctx=280_000)
    lines = watch.emit_lines(_cfg(env), NOW)
    assert lines == ["AGENT CHECK: a5 task 554: silent 75 min / running 4.2 h / context 280k"
                     " - stop it and hand the part to a new agent"]


def test_context_alarm_is_85_percent_of_ladder_warn_tokens(env):
    _attempt(env, "a13", "554", started_ago_h=0.2)
    _journal(env, "a13", idle_min=1, ctx=254_000)
    assert watch.emit_lines(_cfg(env), NOW) == []
    _journal(env, "a13", idle_min=1, ctx=256_000)
    assert watch.emit_lines(_cfg(env), NOW + 16 * 60) == [
        "AGENT CHECK: a13 task 554: context 256k - stop it and hand the part to a new agent"]


def test_context_under_limit_and_no_journal_is_quiet(env):
    _attempt(env, "a6", "554", started_ago_h=0.2)
    _journal(env, "a6", idle_min=1, ctx=200_000)
    assert watch.emit_lines(_cfg(env), NOW) == []


def test_ended_or_finished_attempts_are_not_checked(env):
    _attempt(env, "a7", "554", started_ago_h=5, ended=True)
    _attempt(env, "a8", "554", started_ago_h=5, outcome="done")
    _journal(env, "a7", idle_min=500)
    _journal(env, "a8", idle_min=500)
    assert watch.emit_lines(_cfg(env), NOW) == []


def test_one_line_per_agent_per_repeat_window(env):
    _attempt(env, "a9", "554", started_ago_h=0.5)
    _journal(env, "a9", idle_min=90)
    cfg = _cfg(env)
    assert len(watch.emit_lines(cfg, NOW)) == 1
    assert watch.emit_lines(cfg, NOW + 14 * 60) == []
    assert len(watch.emit_lines(cfg, NOW + 16 * 60)) == 1


def test_thresholds_come_from_settings(env):
    (env["project"] / ".claude" / "orchestra.json").write_text(
        json.dumps({"agent_watch": {"silent_minutes": 20}}), encoding="utf-8")
    _attempt(env, "a10", "554", started_ago_h=0.5)
    _journal(env, "a10", idle_min=25)
    assert len(watch.emit_lines(_cfg(env), NOW)) == 1


def test_defaults_match_the_agreed_thresholds():
    assert config.DEFAULTS["agent_watch.silent_minutes"] == 60
    assert config.DEFAULTS["agent_watch.running_hours"] == 3
    assert config.DEFAULTS["agent_watch.repeat_minutes"] == 15
    assert config.DEFAULTS["hooks.agent_watch"] is True


def _run_hook(env, payload: dict) -> str:
    result = subprocess.run(
        [sys.executable, str(IMPL / "agent_watch.py")], input=json.dumps(payload).encode("utf-8"),
        capture_output=True, env=dict(os.environ), timeout=60)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    return result.stdout.decode("utf-8")


def test_hook_prints_additional_context_for_main_session(env):
    _attempt(env, "a11", "554", started_ago_h=4.2)
    _journal(env, "a11", idle_min=1)
    out = _run_hook(env, {"hook_event_name": "UserPromptSubmit", "session_id": "s"})
    data = json.loads(out)
    assert data["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    # the subprocess reads the real projects folder, which the test does not replace, so the journal is not found and
    # the silence counts from the attempt start: the line has both conditions
    assert "AGENT CHECK: a11 task 554: silent" in data["hookSpecificOutput"]["additionalContext"]
    assert "running 4.2 h" in data["hookSpecificOutput"]["additionalContext"]


def test_hook_is_silent_for_subagent_session(env):
    _attempt(env, "a12", "554", started_ago_h=4.2)
    assert _run_hook(env, {"hook_event_name": "UserPromptSubmit", "agent_id": "x"}) == ""


def test_hook_is_silent_without_journal(env):
    assert _run_hook(env, {"hook_event_name": "SessionStart"}) == ""
