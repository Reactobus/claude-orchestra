"""0.10.67: a subagent's compaction must not set the compact-gate mark of the main session.

Run as a subprocess of after_compact.py, the way Claude Code runs it. The hook treats a compaction as a subagent's
only on a positive sign: an explicit agent_id, or a subagent journal of this session (<folder>/<session_id>/subagents)
changed in the last 2 minutes with a compact_boundary not older than 30 s and newer than the main journal's last one.
Every other case keeps the main-session behaviour (the mark is set).

AFTER_COMPACT_926 (environment variable) points the same tests at another copy of the hook: the old one, to show that
the subagent cases are red there.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AFTER = Path(os.environ.get("AFTER_COMPACT_926") or (ROOT / "hooks" / "impl" / "after_compact.py"))
SID = "sess-926-main"


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _boundary(delta: timedelta) -> dict:
    return {"type": "system", "subtype": "compact_boundary", "timestamp": _iso(delta)}


def _main_journal(tmp_path, boundary_delta: timedelta | None) -> str:
    """The main journal: an orchestrator skill call and, optionally, a compact_boundary at the given age."""
    lines = [{"type": "user", "message": {"content": "orchestrator, come"}},
             {"type": "assistant", "message": {"content": [
                 {"type": "tool_use", "name": "Skill", "input": {"skill": "orchestra-kit:orchestrator"}}]}}]
    if boundary_delta is not None:
        lines.insert(1, _boundary(boundary_delta))
    path = tmp_path / "main.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in lines) + "\n", encoding="utf-8")
    return str(path)


def _agent_journal(tmp_path, boundary_delta: timedelta, name="agent-a1.jsonl"):
    """A subagent journal of this session, written now (fresh mtime), with a boundary at the given age."""
    folder = tmp_path / SID / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(_boundary(boundary_delta)) + "\n", encoding="utf-8")


def _run(payload):
    proc = subprocess.run([sys.executable, str(AFTER)], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, timeout=60, env=dict(os.environ))
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode("utf-8", "replace").strip()
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def _marks(state_root):
    return [p for p in state_root.rglob("*.json") if "compact-gate" in p.parts]


def _payload(transcript_path, **extra):
    payload = {"session_id": SID, "source": "compact", "hook_event_name": "SessionStart",
               "transcript_path": transcript_path}
    payload.update(extra)
    return payload


def _mark_session_orchestrator():
    """The session's state file says orchestrator (the Skill call of the gate's post hook writes it)."""
    run_gate = [sys.executable, str(ROOT / "hooks" / "impl" / "compact_skill_gate.py"), "post"]
    payload = {"session_id": SID, "tool_name": "Skill", "tool_input": {"skill": "orchestra-kit:orchestrator"}}
    subprocess.run(run_gate, input=json.dumps(payload).encode("utf-8"), capture_output=True, timeout=60,
                   env=dict(os.environ), check=True)


# --- the positive sign of a subagent: fresh subagent boundary, newer than the main one ---

def test_old_main_boundary_and_fresh_agent_boundary_sets_no_mark(tmp_path, state_root):
    path = _main_journal(tmp_path, timedelta(hours=-2))
    _agent_journal(tmp_path, timedelta(seconds=-3))
    text = _run(_payload(path))
    assert _marks(state_root) == []
    assert "CONTEXT WAS JUST COMPACTED" in text
    assert "executor" in text
    assert "orchestra-kit:orchestrator" not in text
    assert "MODEL LADDER" not in text


def test_missing_main_boundary_and_fresh_agent_boundary_sets_no_mark(tmp_path, state_root):
    path = _main_journal(tmp_path, None)
    _agent_journal(tmp_path, timedelta(seconds=-3))
    _run(_payload(path))
    assert _marks(state_root) == []


def test_explicit_agent_id_sets_no_mark(tmp_path, state_root):
    path = _main_journal(tmp_path, timedelta(seconds=-5))
    text = _run(_payload(path, agent_id="a1b2c3"))
    assert _marks(state_root) == []
    assert "MODEL LADDER" not in text


# --- no positive sign: the main-session behaviour (the mark is set) ---

def test_missing_main_boundary_and_no_agents_sets_mark(tmp_path, state_root):
    path = _main_journal(tmp_path, None)
    text = _run(_payload(path))
    assert len(_marks(state_root)) == 1
    assert "If you are the orchestrator" in text
    assert "MODEL LADDER" in text


def test_old_main_boundary_and_no_agents_sets_mark(tmp_path, state_root):
    path = _main_journal(tmp_path, timedelta(hours=-2))
    _run(_payload(path))
    assert len(_marks(state_root)) == 1


def test_old_agent_boundary_five_minutes_ago_sets_mark(tmp_path, state_root):
    # the subagent journal was written now, but its boundary is five minutes old: not a fresh subagent compaction
    path = _main_journal(tmp_path, timedelta(hours=-2))
    _agent_journal(tmp_path, timedelta(minutes=-5))
    _run(_payload(path))
    assert len(_marks(state_root)) == 1


def test_fresh_agent_boundary_older_than_fresh_main_boundary_sets_mark(tmp_path, state_root):
    # both fresh and the main session is the newer one: the main session compacted
    path = _main_journal(tmp_path, timedelta(seconds=-1))
    _agent_journal(tmp_path, timedelta(seconds=-5))
    text = _run(_payload(path))
    assert len(_marks(state_root)) == 1
    assert "MODEL LADDER" in text


def test_unreadable_journal_follows_orchestrator_state(tmp_path, state_root):
    # no journal file: as before, the mark follows the session's orchestrator state file
    _mark_session_orchestrator()
    text = _run(_payload(str(tmp_path / "missing.jsonl")))
    assert len(_marks(state_root)) == 1
    assert "If you are the orchestrator" in text


def test_unreadable_journal_without_orchestrator_state_sets_no_mark(tmp_path, state_root):
    _run(_payload(str(tmp_path / "missing.jsonl")))
    assert _marks(state_root) == []


def test_broken_journal_lines_do_not_crash_and_keep_main_behaviour(tmp_path, state_root):
    path = tmp_path / "broken.jsonl"
    path.write_text("not json\n{\"type\": \"system\", \"subtype\": \"compact_boundary\", \"timestamp\": \"junk\"}\n",
                    encoding="utf-8")
    _mark_session_orchestrator()
    _run(_payload(str(path)))
    assert len(_marks(state_root)) == 1


def test_broken_agent_journal_is_skipped(tmp_path, state_root):
    path = _main_journal(tmp_path, timedelta(hours=-2))
    folder = tmp_path / SID / "subagents"
    folder.mkdir(parents=True)
    (folder / "agent-bad.jsonl").write_text("junk\n", encoding="utf-8")
    _run(_payload(path))
    assert len(_marks(state_root)) == 1
