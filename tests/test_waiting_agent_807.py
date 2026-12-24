# ruff: noqa: E501  (long lines here are transcript JSON strings)
"""Task 807 (and 829): an agent that ended its turn while its own background work runs is not finished.

Synthetic transcripts only. Covers the two launch texts of a background command (a background launch and a foreground
command that outlived its timeout and was moved to the background), the completion notice, the stallwake alarm rule,
and the second transcript root (ladder.transcript_dirs).
"""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "hooks" / "impl"))
_spec = importlib.util.spec_from_file_location("ladder_hook", ROOT / "hooks" / "impl" / "ladder.py")
ladder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ladder)

import stallwake  # noqa: E402

AGENT = "9f8e7d6c5b4a3920"
LAUNCH_BG = "Command running in background with ID: bg807a. Output is being written to: x.output."
LAUNCH_TIMEOUT = ("Command did not complete within its 120s timeout and was moved to the background (ID: bg807b). "
                  "Output is being written to: y.output. You will be notified when it completes.")


def _usage(mid):
    return {"id": mid, "content": [{"type": "text", "text": "x"}],
            "usage": {"input_tokens": 2, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                      "output_tokens": 5, "output_tokens_details": {"thinking_tokens": 0}}}


def _transcript(root, agent_id, launch, notified_id=None):
    """Agent subagent transcript under <root>/proj/sess/subagents/: the agent launches a background command with the
    given tool_result text, ends its turn, and (optionally) a completion notice for notified_id comes later."""
    sub = root / "proj" / "sess" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    rows = [
        {"type": "user", "timestamp": "2026-12-24T10:00:00.000Z", "message": {"role": "user", "content": "task"}},
        {"type": "assistant", "timestamp": "2026-12-24T10:00:01.000Z",
         "message": dict(_usage("m1"), content=[{"type": "tool_use", "id": "t1", "name": "Bash",
                                                 "input": {"command": "vm.sh run x", "run_in_background": True}}])},
        {"type": "user", "timestamp": "2026-12-24T10:00:02.000Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": launch}]}},
        {"type": "assistant", "timestamp": "2026-12-24T10:00:03.000Z", "message": _usage("m2")},
    ]
    if notified_id:
        rows.append({"type": "user", "timestamp": "2026-12-24T10:05:00.000Z",
                     "message": {"role": "user", "content": "[SYSTEM NOTIFICATION - NOT USER INPUT]\n<task-notification>\n<task-id>"
                                 + notified_id + "</task-id>\n<status>completed</status>\n</task-notification>"}})
    path = sub / f"agent-{agent_id}.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps({"finished": True}), encoding="utf-8")
    return path


def _env(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [])
    return tmp_path / "projects"


def test_background_launch_without_notice_is_live(tmp_path, monkeypatch):
    t = _transcript(_env(tmp_path, monkeypatch), AGENT, LAUNCH_BG)
    assert ladder.live_background(t) == {"bg807a"}
    assert ladder.agent_finished(AGENT) is False


def test_timed_out_command_moved_to_background_is_live(tmp_path, monkeypatch):
    # 829/807: the foreground launch that outlived its timeout was not recognised, so the agent looked finished
    t = _transcript(_env(tmp_path, monkeypatch), AGENT, LAUNCH_TIMEOUT)
    assert ladder.live_background(t) == {"bg807b"}
    assert ladder.agent_finished(AGENT) is False
    rec = ladder.new_record(AGENT, "807", "hooks", 1, "haiku", "medium")
    assert ladder.collect_one(rec) is True
    assert rec["ended"] is None


def test_timed_out_command_notified_is_finished(tmp_path, monkeypatch):
    t = _transcript(_env(tmp_path, monkeypatch), AGENT, LAUNCH_TIMEOUT, notified_id="bg807b")
    assert ladder.live_background(t) == set()
    assert ladder.agent_finished(AGENT) is True
    rec = ladder.new_record(AGENT, "807", "hooks", 1, "haiku", "medium")
    assert ladder.collect_one(rec) is True
    assert rec["ended"] == "2026-12-24T10:05:00.000Z"


def test_other_notice_does_not_close_the_live_command(tmp_path, monkeypatch):
    t = _transcript(_env(tmp_path, monkeypatch), AGENT, LAUNCH_TIMEOUT, notified_id="bg807x")
    assert ladder.live_background(t) == {"bg807b"}


def test_stallwake_counts_the_timed_out_command_as_open(tmp_path, monkeypatch):
    t = _transcript(_env(tmp_path, monkeypatch), AGENT, LAUNCH_TIMEOUT)
    assert stallwake.open_background(t) == 1
    t2 = _transcript(tmp_path / "other", AGENT, LAUNCH_TIMEOUT, notified_id="bg807b")
    assert stallwake.open_background(t2) == 0


def test_extra_transcript_root_is_searched_after_the_default(tmp_path, monkeypatch):
    # 807, part 2: the second account's projects folder, given by the key ladder.transcript_dirs
    work = tmp_path / "second-config" / "projects"
    t = _transcript(work, AGENT, LAUNCH_BG)
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [])
    assert ladder.find_transcript(AGENT) is None
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [work])
    assert ladder.find_transcript(AGENT) == t
    assert ladder.agent_finished(AGENT) is False


def test_default_root_wins_over_extra_root(tmp_path, monkeypatch):
    default = _transcript(tmp_path / "projects", AGENT, LAUNCH_BG)
    _transcript(tmp_path / "second-config" / "projects", AGENT, LAUNCH_BG)
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [tmp_path / "second-config" / "projects"])
    assert ladder.find_transcript(AGENT) == default


def test_missing_extra_root_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [tmp_path / "no-such"])
    assert ladder.find_transcript(AGENT) is None


def test_transcript_dirs_default_is_empty():
    import config
    assert config.DEFAULTS["ladder.transcript_dirs"] == []
