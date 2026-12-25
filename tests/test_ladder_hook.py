# ruff: noqa: E501  (long lines here are transcript JSON strings and CLI arguments)
"""Tests of the model ladder accounting: hooks/impl/ladder.py.

The transcript is synthetic (as the Claude Code subagent transcript: assistant lines with message.id and usage, user with tool_result).
All paths (docs/ladder, ~/.claude/projects, output/orchestrator) are overridden to tmp_path.
"""
import importlib.util
import io
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ladder_hook", ROOT / "hooks" / "impl" / "ladder.py")
ladder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ladder)

AGENT = "a1b2c3d4e5f60718"
CLASSES_MD = """# Classes
- `hooks` - hooks
- `support-quality` - supports
- `web-server` - server
- `rust-port-ref` - port of a reference to Rust
- `rust-clean-room` - clean-room port to Rust
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    ld = tmp_path / "ladder"
    ld.mkdir()
    # the plugin reads the classes by the key ladder.classes_file from the project root (ROOT)
    classes = tmp_path / ladder._CFG.get("ladder.classes_file")
    classes.parent.mkdir(parents=True, exist_ok=True)
    classes.write_text(CLASSES_MD, encoding="utf-8")
    monkeypatch.setattr(ladder, "ROOT", tmp_path)
    # the quality-class rule is project-specific (ladder.min_level); the test sets it explicitly
    monkeypatch.setattr(ladder, "MIN_LEVEL", {"support-quality": 13})
    # the class starting steps and exempt types are project-specific too; the test sets them explicitly
    monkeypatch.setattr(ladder, "CLASS_START", {"rust-port-ref": 2})
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", set())
    state = tmp_path / "state"
    state.mkdir()
    live = state / "ladder"
    monkeypatch.setattr(ladder, "LADDER_DIR", ld)
    monkeypatch.setattr(ladder, "LIVE_DIR", live)
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(ladder, "STATE_DIR", state)
    monkeypatch.setattr(ladder, "BOARD", state / "board.md")
    return tmp_path


def _write_transcript(tmp, agent_id, finished=True):
    sub = tmp / "projects" / "proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    rows = [
        {"type": "user", "timestamp": "2026-12-02T10:00:00.000Z", "message": {"role": "user", "content": "task"}},
        # one message in streaming: two lines with one id and the same usage - count once
        {"type": "assistant", "timestamp": "2026-12-02T10:00:01.000Z",
         "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "Bash"}],
                     "usage": {"input_tokens": 2, "cache_creation_input_tokens": 100,
                               "cache_read_input_tokens": 1000, "output_tokens": 50,
                               "output_tokens_details": {"thinking_tokens": 10}}}},
        {"type": "assistant", "timestamp": "2026-12-02T10:00:01.500Z",
         "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "Bash"}],
                     "usage": {"input_tokens": 2, "cache_creation_input_tokens": 100,
                               "cache_read_input_tokens": 1000, "output_tokens": 50,
                               "output_tokens_details": {"thinking_tokens": 10}}}},
        {"type": "user", "timestamp": "2026-12-02T10:00:02.000Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                  "content": "boom"}]}},
        {"type": "user", "timestamp": "2026-12-02T10:00:03.000Z",
         "message": {"role": "user", "content": "continue"}},
        {"type": "assistant", "timestamp": "2026-12-02T10:00:10.000Z",
         "message": {"id": "m2", "content": [{"type": "tool_use", "id": "t2", "name": "Edit"}],
                     "usage": {"input_tokens": 3, "cache_creation_input_tokens": 0,
                               "cache_read_input_tokens": 0, "output_tokens": 7,
                               "output_tokens_details": {"thinking_tokens": 0}}}},
        {"type": "user", "timestamp": "2026-12-02T10:00:11.000Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2",
                                                  "content": "hook PreToolUse denied this tool: block"}]}},
    ]
    path = sub / f"agent-{agent_id}.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    meta = {"model": "haiku", "effort": "low", "description": "test", "finished": finished}
    (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return path


def _agent_payload(prompt, **extra):
    ti = {"description": "test", "prompt": prompt, "subagent_type": "general-purpose",
          "run_in_background": True, "model": "haiku", "effort": "low"}
    ti.update(extra)
    return {"tool_name": "Agent", "tool_input": ti}


def _deny_reason(capsys):
    out = capsys.readouterr().out
    assert out, "expected a deny, the output is empty"
    d = json.loads(out)["hookSpecificOutput"]
    assert d["permissionDecision"] == "deny"
    return d["permissionDecisionReason"]


# ---------- transcript parsing ----------

def test_transcript_counts_each_message_once(env):
    path = _write_transcript(env, AGENT)
    agg = ladder.parse_transcript(path)
    assert agg["input_tokens"] == 2 + 3          # m1 counted once, not 2+2
    assert agg["cache_creation_tokens"] == 100
    assert agg["cache_read_tokens"] == 1000
    assert agg["output_tokens"] == 50 + 7
    assert agg["thinking_tokens"] == 10
    assert agg["api_calls"] == 2
    assert agg["tool_calls"] == 2
    assert agg["tool_errors"] == 1
    assert agg["hook_blocks"] == 1
    assert agg["wall_ms"] == 11000
    assert agg["resumes"] == 1                   # the second plain user message


def test_collect_fills_auto_and_times(env):
    _write_transcript(env, AGENT)
    rec = ladder.new_record(AGENT, "999", "hooks", 1, "haiku", "low")
    assert ladder.collect_one(rec) is True
    assert rec["auto"]["api_calls"] == 2
    assert rec["started"] == "2026-12-02T10:00:00.000Z"
    assert rec["ended"] == "2026-12-02T10:00:11.000Z"


def _write_bg_transcript(tmp, agent_id, notified):
    """The agent ends its turn with a background command of its own; the completion notice is there or not."""
    sub = tmp / "projects" / "proj" / "sess" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    rows = [
        {"type": "user", "timestamp": "2026-12-21T10:00:00.000Z", "message": {"role": "user", "content": "task"}},
        {"type": "assistant", "timestamp": "2026-12-21T10:00:01.000Z",
         "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "Bash"}],
                     "usage": {"input_tokens": 2, "cache_creation_input_tokens": 0,
                               "cache_read_input_tokens": 0, "output_tokens": 5,
                               "output_tokens_details": {"thinking_tokens": 0}}}},
        {"type": "user", "timestamp": "2026-12-21T10:00:02.000Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                                  "content": "Command running in background with ID: bg700x. Output is being written to: x.output."}]}},
        {"type": "assistant", "timestamp": "2026-12-21T10:00:03.000Z",
         "message": {"id": "m2", "content": [{"type": "text", "text": "cargo test queued, waiting for the notice (task bg700x)."}],
                     "usage": {"input_tokens": 2, "cache_creation_input_tokens": 0,
                               "cache_read_input_tokens": 0, "output_tokens": 5,
                               "output_tokens_details": {"thinking_tokens": 0}}}},
    ]
    if notified:
        rows.append({"type": "user", "timestamp": "2026-12-21T10:05:00.000Z",
                     "message": {"role": "user", "content": "[SYSTEM NOTIFICATION - NOT USER INPUT]\n<task-notification>\n<task-id>bg700x</task-id>\n<status>completed</status>\n</task-notification>"}})
    path = sub / f"agent-{agent_id}.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    meta = {"model": "haiku", "effort": "medium", "description": "test", "finished": True}
    (sub / f"agent-{agent_id}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return path


def test_collect_no_ended_while_agent_waits_on_background(env):
    # the agent ended its turn, its background command has no completion notice: the attempt is not ended
    t = _write_bg_transcript(env, AGENT, notified=False)
    assert ladder.live_background(t) == {"bg700x"}
    assert ladder.agent_finished(AGENT) is False
    rec = ladder.new_record(AGENT, "700", "hooks", 1, "haiku", "medium")
    assert ladder.collect_one(rec) is True
    assert rec["ended"] is None


def test_collect_ended_when_background_is_notified(env):
    # the same agent after the completion notice: ended, as an agent without background work
    t = _write_bg_transcript(env, AGENT, notified=True)
    assert ladder.live_background(t) == set()
    assert ladder.agent_finished(AGENT) is True
    rec = ladder.new_record(AGENT, "700", "hooks", 1, "haiku", "medium")
    assert ladder.collect_one(rec) is True
    assert rec["ended"] == "2026-12-21T10:05:00.000Z"


def test_collect_ended_without_background_is_unchanged(env):
    # the agent without any background command: ended from its last line, as before 0.10.56
    _write_transcript(env, AGENT)
    assert ladder.live_background(ladder.read_meta(AGENT)[0]) == set()
    assert ladder.agent_finished(AGENT) is True


# ---------- PreToolUse[Agent] ----------

def test_pre_denies_without_ladder_line(env, capsys):
    ladder.hook_pre(_agent_payload("just a task"))
    assert "LADDER" in _deny_reason(capsys)


def test_pre_denies_step_mismatch(env, capsys):
    ladder.hook_pre(_agent_payload("LADDER: task=104 class=hooks step=3"))  # haiku low = 1
    assert "does not match" in _deny_reason(capsys)


def test_pre_allows_matching_step(env, capsys):
    ladder.hook_pre(_agent_payload("LADDER: task=104 class=hooks step=1"))
    assert capsys.readouterr().out == ""


def test_pre_denies_missing_model_or_effort(env, capsys):
    ladder.hook_pre(_agent_payload("LADDER: task=104 class=hooks step=1", effort=None))
    assert "model and effort" in _deny_reason(capsys)


def test_pre_denies_support_quality_below_13(env, capsys):
    ladder.hook_pre(_agent_payload("LADDER: task=1 class=support-quality step=8", model="sonnet", effort="high"))
    assert "13" in _deny_reason(capsys)


def test_pre_allows_support_quality_from_13(env, capsys, monkeypatch):
    # a class missing from ladder.class_start starts at step 1 (0.10.62): this class starts at 13 by its own rule
    monkeypatch.setattr(ladder, "CLASS_START", {"rust-port-ref": 2, "support-quality": 13})
    ladder.hook_pre(_agent_payload("LADDER: task=1 class=support-quality step=13", model="opus", effort="high"))
    assert capsys.readouterr().out == ""


def test_pre_ignores_subagents_and_foreground(env, capsys):
    ladder.hook_pre(dict(_agent_payload("no line"), agent_id="zz"))
    ladder.hook_pre(_agent_payload("no line", run_in_background=False))
    ladder.hook_pre(_agent_payload("no line", subagent_type="fork"))  # kept unchecked for compatibility
    assert capsys.readouterr().out == ""


def test_pre_checks_every_background_type(env, capsys):
    """The hook used to skip every type except general-purpose; executor-lite was never checked."""
    ladder.hook_pre(_agent_payload("no line", subagent_type="executor-lite"))
    assert "LADDER" in _deny_reason(capsys)


def test_pre_exempt_type_is_skipped(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", {"Explore"})
    ladder.hook_pre(_agent_payload("no line", subagent_type="Explore"))
    assert capsys.readouterr().out == ""
    ladder.hook_pre(_agent_payload("no line", subagent_type="executor-lite"))  # not exempt - checked
    assert "LADDER" in _deny_reason(capsys)


def test_pre_exempt_type_without_task_number_is_skipped(env, monkeypatch, capsys):
    """An exempt helper whose prompt names no task is launched without a LADDER line (0.10.47 keeps this)."""
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", {"Explore"})
    ladder.hook_pre(_agent_payload("look at the folder layout", subagent_type="Explore"))
    assert capsys.readouterr().out == ""


def test_pre_exempt_type_naming_a_task_without_ladder_is_denied(env, monkeypatch, capsys):
    """The exemption does not hold when the prompt names a task: the refusal asks for a LADDER line."""
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", {"Explore"})
    ladder.hook_pre(_agent_payload("Task 608: audit the hook", subagent_type="Explore"))
    reason = _deny_reason(capsys)
    assert "LADDER: task=<N>" in reason
    assert "exempt" in reason


def test_pre_exempt_type_naming_a_task_with_right_ladder_passes(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", {"Explore"})
    prompt = "LADDER: task=608 class=hooks step=1\nTask 608: audit the hook"
    ladder.hook_pre(_agent_payload(prompt, subagent_type="Explore"))
    assert capsys.readouterr().out == ""


def test_pre_fork_naming_a_task_stays_unchecked(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", set())
    ladder.hook_pre(_agent_payload("Task 608: fork work", subagent_type="fork"))
    assert capsys.readouterr().out == ""


def _claude_code_payload(prompt, **ti_extra):
    """The input as Claude Code sends it: no run_in_background key; a top-level effort is the session's."""
    ti = {"description": "test", "prompt": prompt, "subagent_type": "executor-lite", "model": "opus", "effort": "high"}
    ti.update(ti_extra)
    return {"tool_name": "Agent", "tool_input": ti, "effort": {"level": "high"}}


def test_pre_missing_run_in_background_counts_as_background(env, capsys):
    """A launch without the key counts as background (the hook's own input record from Claude Code)."""
    ladder.hook_pre(_claude_code_payload("no line"))
    assert "LADDER" in _deny_reason(capsys)


def test_pre_exact_claude_code_shape_denies_step_above_class_start(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "CLASS_START", {"rust-clean-room": 8})
    prompt = "LADDER: task=106 class=rust-clean-room step=13 model=opus effort=high"
    ladder.hook_pre(_claude_code_payload(prompt))
    reason = _deny_reason(capsys)
    assert "starts at step 8" in reason


def test_pre_run_in_background_false_is_foreground(env, capsys):
    ladder.hook_pre(_claude_code_payload("no line", run_in_background=False))
    assert capsys.readouterr().out == ""


def test_pre_default_exempt_helpers_are_skipped_without_ladder(env, monkeypatch, capsys):
    """The built-in helper types from config.py are skipped with no LADDER line (the plugin default, not a test set)."""
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", set(ladder._config.DEFAULTS["ladder.exempt_agent_types"]))
    ladder.hook_pre(_claude_code_payload("no line", subagent_type="Explore"))
    assert capsys.readouterr().out == ""
    assert "Explore" in ladder._config.DEFAULTS["ladder.exempt_agent_types"]


def test_pre_executor_without_ladder_is_denied_without_run_in_background(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "EXEMPT_TYPES", set(ladder._config.DEFAULTS["ladder.exempt_agent_types"]))
    ladder.hook_pre(_claude_code_payload("no line", subagent_type="executor-lite"))
    assert "LADDER" in _deny_reason(capsys)


def test_post_skips_foreground_like_pre(env):
    prompt = "LADDER: task=107 class=hooks step=1"
    payload = {"tool_name": "Agent", "tool_input": {"prompt": prompt, "model": "haiku", "effort": "low",
                                                    "run_in_background": False},
               "tool_response": {"agentId": AGENT}}
    ladder.hook_post(payload)
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl") == []


def test_class_start_denies_step_above_start_without_prev(env, capsys):
    ladder.hook_pre(_agent_payload("LADDER: task=105 class=rust-port-ref step=13", model="opus", effort="high",
                                   subagent_type="executor-lite"))
    reason = _deny_reason(capsys)
    assert "starts at step 2" in reason and "LADDER-OVERRIDE" in reason and "prev=" in reason


def _record_attempt(outcome, cls="rust-port-ref", attempt="e1e1e1e1e1e1e1e1"):
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl",
                       [dict(ladder.new_record(attempt, "372", cls, 2, "haiku", "medium"), outcome=outcome)])
    return attempt


def test_class_start_allows_prev_on_escalated_same_class(env, capsys):
    aid = _record_attempt("escalated")
    ladder.hook_pre(_agent_payload(f"LADDER: task=105 class=rust-port-ref step=13 prev={aid}", model="opus",
                                   effort="high"))
    assert capsys.readouterr().out == ""


def test_class_start_denies_prev_not_escalated(env, capsys):
    aid = _record_attempt("accepted")
    ladder.hook_pre(_agent_payload(f"LADDER: task=105 class=rust-port-ref step=13 prev={aid}", model="opus",
                                   effort="high"))
    assert "is not an escalated attempt" in _deny_reason(capsys)


def test_class_start_denies_prev_of_other_class(env, capsys):
    aid = _record_attempt("escalated", cls="hooks")
    ladder.hook_pre(_agent_payload(f"LADDER: task=105 class=rust-port-ref step=13 prev={aid}", model="opus",
                                   effort="high"))
    assert "is not an escalated attempt" in _deny_reason(capsys)


def _owner_says(tmp, text):
    """The owner's last message (a user journal line) - the only source of a LADDER-OVERRIDE line (0.10.20)."""
    path = tmp / "owner.jsonl"
    path.write_text(json.dumps({"type": "user", "origin": {"kind": "human"},
                                "message": {"role": "user", "content": text}}, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return str(path)


def test_class_start_override_allows_and_is_recorded(env, capsys):
    reason = "the Haiku attempt broke on a parser the brief did not cover"
    prompt = "LADDER: task=105 class=rust-port-ref step=13"
    owner = _owner_says(env, f"LADDER-OVERRIDE: {reason}")
    ladder.hook_pre({"tool_name": "Agent", "transcript_path": owner, "tool_input": {
        "description": "test", "prompt": prompt, "subagent_type": "general-purpose", "run_in_background": True,
        "model": "opus", "effort": "high"}})
    assert capsys.readouterr().out == ""
    ladder.hook_post({"tool_name": "Agent", "transcript_path": owner,
                      "tool_input": {"prompt": prompt, "model": "opus", "effort": "high"},
                      "tool_response": {"agentId": AGENT}})
    rec = ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]
    assert rec["override"] == reason and rec["step"] == 13


def test_class_start_short_override_is_denied(env, capsys):
    owner = _owner_says(env, "LADDER-OVERRIDE: too short")
    ladder.hook_pre({"tool_name": "Agent", "transcript_path": owner, "tool_input": {
        "description": "test", "prompt": "LADDER: task=105 class=rust-port-ref step=13",
        "subagent_type": "general-purpose", "run_in_background": True, "model": "opus", "effort": "high"}})
    assert "shorter than 20" in _deny_reason(capsys)


def test_class_start_override_in_model_prompt_is_ignored(env, capsys):
    owner = _owner_says(env, "start the work on the parser")
    prompt = "LADDER: task=105 class=rust-port-ref step=13\nLADDER-OVERRIDE: the model wrote this line for itself"
    ladder.hook_pre({"tool_name": "Agent", "transcript_path": owner, "tool_input": {
        "description": "test", "prompt": prompt, "subagent_type": "general-purpose", "run_in_background": True,
        "model": "opus", "effort": "high"}})
    assert "is above it and needs one of" in _deny_reason(capsys)


def test_class_start_allows_step_below_start(env, capsys):
    ladder.hook_pre(_agent_payload("LADDER: task=105 class=rust-port-ref step=1", model="haiku", effort="low"))
    assert capsys.readouterr().out == ""


# ---------- PostToolUse[Agent] and CLI ----------

def test_post_records_running_attempt_with_prev(env):
    payload = {"tool_name": "Agent",
               "tool_input": {"prompt": "LADDER: task=108 class=web-server step=2 prev=a0 ",
                              "model": "haiku", "effort": "medium"},
               "tool_response": {"status": "async_launched", "details": {"agentId": AGENT}}}
    ladder.hook_post(payload)
    rows = ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")
    assert len(rows) == 1
    assert rows[0]["attempt"] == AGENT and rows[0]["outcome"] == "running"
    assert rows[0]["prev_attempt"] == "a0" and rows[0]["step"] == 2
    ladder.hook_post(payload)  # a repeat does not duplicate
    assert len(ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")) == 1


def test_start_close_export(env, capsys):
    _write_transcript(env, AGENT)
    p = ladder.build_parser()
    a = p.parse_args(["start", "--attempt", AGENT, "--task", "367", "--class", "hooks", "--step", "1",
                      "--model", "haiku", "--effort", "low"])
    ladder.cmd_start(a)
    a = p.parse_args(["close", AGENT, "--outcome", "escalated", "--rounds", "4",
                      "--violation", "script-edit:cat >>", "--findings", "2", "--questions", "1",
                      "--tests", "10/1", "--reason", "2: tests red at review",
                      "--economy", "no excess: one edit pass and one test run"])
    ladder.cmd_close(a)
    rec = ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]
    assert rec["outcome"] == "escalated" and rec["rounds_red"] == 4
    assert rec["violations"] == [{"kind": "script-edit", "note": "cat >>"}]
    assert rec["tests"] == {"passed": 10, "failed": 1}
    assert rec["auto"]["api_calls"] == 2
    assert rec["economy"] == "no excess: one edit pass and one test run"
    csv_path = env / "out.csv"
    ladder.cmd_export(p.parse_args(["export", "--csv", str(csv_path)]))
    lines = csv_path.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("source,schema,attempt")
    assert len(lines) == 2 and AGENT in lines[1] and "script-edit" in lines[1]


def test_close_rejects_bad_violation_and_escalation_without_reason(env):
    _write_transcript(env, AGENT)
    p = ladder.build_parser()
    ladder.cmd_start(p.parse_args(["start", "--attempt", AGENT, "--task", "1", "--class", "hooks", "--step", "1",
                                   "--model", "haiku", "--effort", "low"]))
    with pytest.raises(SystemExit):
        ladder.cmd_close(p.parse_args(["close", AGENT, "--outcome", "accepted", "--violation", "magic:x"]))
    with pytest.raises(SystemExit):
        ladder.cmd_close(p.parse_args(["close", AGENT, "--outcome", "escalated"]))


def test_close_refuses_without_economy(env):
    """Close without --economy or with a short text is refused, the record does not change."""
    _write_transcript(env, AGENT)
    p = ladder.build_parser()
    ladder.cmd_start(p.parse_args(["start", "--attempt", AGENT, "--task", "434", "--class", "hooks", "--step", "2",
                                   "--model", "haiku", "--effort", "medium"]))
    with pytest.raises(SystemExit, match="--economy"):
        ladder.cmd_close(p.parse_args(["close", AGENT, "--outcome", "accepted"]))
    with pytest.raises(SystemExit, match="--economy"):
        ladder.cmd_close(p.parse_args(["close", AGENT, "--outcome", "accepted", "--economy", "short"]))
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["outcome"] == "running"


GOOD_CHECK = "five screens, marked figures only => 15 names in the list, unmarked figure 7 absent"


def _ledger(tmp, rows):
    path = tmp / "output" / "orchestrator" / "requests.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _start_task(tmp):
    _write_transcript(tmp, AGENT)
    p = ladder.build_parser()
    ladder.cmd_start(p.parse_args(["start", "--attempt", AGENT, "--task", "77", "--class", "hooks", "--step", "1",
                                   "--model", "haiku", "--effort", "low"]))
    return p


def _close(p, *extra):
    ladder.cmd_close(p.parse_args(["close", AGENT, "--economy", "no excess: one edit pass and one test run", *extra]))


def test_accepted_needs_a_check(env):
    p = _start_task(env)
    with pytest.raises(SystemExit, match="needs 1 --check"):
        _close(p, "--outcome", "accepted")
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["outcome"] == "running"
    _close(p, "--outcome", "accepted", "--check", GOOD_CHECK)
    rec = ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]
    assert rec["outcome"] == "accepted"
    assert rec["checks"] == [{"requirement": "five screens, marked figures only",
                              "evidence": "15 names in the list, unmarked figure 7 absent"}]


def test_check_refuses_empty_words_and_bad_format(env):
    p = _start_task(env)
    for bad, text in [("requirement => done", "not a proof"), ("requirement => Отчёт агента", "not a proof"),
                      ("requirement => short ev", "not a proof"), ("no separator here", "expected"),
                      (" => 15 names in the list here", "expected"), ("requirement => ", "expected")]:
        with pytest.raises(SystemExit, match=text):
            _close(p, "--outcome", "accepted", "--check", bad)
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["outcome"] == "running"


def test_checks_count_follows_owner_requests_of_the_task(env):
    _ledger(env, [
        {"id": "r1", "ts": 1, "status": "open", "task": "77", "text": "Build the scene from five screens"},
        {"id": "r2", "ts": 2, "status": "closed", "resolution": "task 77", "text": "Check the names " + "x" * 300},
        {"id": "r3", "ts": 3, "status": "closed", "resolution": "task 999", "text": "someone else's request"},
    ])
    p = _start_task(env)
    with pytest.raises(SystemExit) as err:
        _close(p, "--outcome", "accepted", "--check", GOOD_CHECK)
    text = str(err.value)
    assert "needs 2 --check (got 1)" in text
    assert "1. Build the scene from five screens" in text and "2. Check the names" in text
    assert "someone else's request" not in text and "x" * 201 not in text
    assert "A request that is not about this attempt: close it in the ledger as answered or with its own task." in text
    _close(p, "--outcome", "accepted", "--check", GOOD_CHECK, "--check", "second file => hash a1b2c3d4 matches")
    assert len(ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["checks"]) == 2


def test_requests_before_the_last_accepted_attempt_do_not_count(env):
    """A multi-part task: the second attempt counts only the requests opened after the first accepted one ended."""
    _ledger(env, [
        {"id": "r1", "ts": 1000, "status": "open", "task": "77", "text": "Build the scene from five screens"},
        {"id": "r2", "ts": 2000, "status": "closed", "resolution": "task 77", "text": "Check the list of names"},
    ])
    ladder.LIVE_DIR.mkdir(parents=True, exist_ok=True)
    # the first part, accepted at 1500 s (epoch): its ended is an ISO 8601 string, as close writes it
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl",
                       [{"attempt": "b0", "task": "77", "outcome": "accepted", "ended": "1970-01-01T00:25:00Z"}])
    p = _start_task(env)
    with pytest.raises(SystemExit) as err:
        _close(p, "--outcome", "accepted")
    text = str(err.value)
    assert "needs 1 --check (got 0)" in text
    assert "1. Check the list of names" in text and "Build the scene" not in text
    _close(p, "--outcome", "accepted", "--check", GOOD_CHECK)
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[-1]["outcome"] == "accepted"


def test_latest_ledger_state_counts(env):
    _ledger(env, [
        {"id": "r1", "ts": 1, "status": "open", "task": "77", "text": "first request"},
        {"id": "r1", "ts": 2, "status": "closed", "resolution": "answered", "text": "first request"},
    ])
    p = _start_task(env)
    _close(p, "--outcome", "accepted", "--check", GOOD_CHECK)  # the request was closed as answered: not counted
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["outcome"] == "accepted"


def test_escalated_and_abandoned_need_no_check(env):
    p = _start_task(env)
    _close(p, "--outcome", "abandoned")
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["outcome"] == "abandoned"


def test_switch_off_skips_the_count(env, monkeypatch):
    monkeypatch.setattr(ladder, "ACCEPT_CHECKS", False)
    _ledger(env, [{"id": "r1", "ts": 1, "status": "open", "task": "77", "text": "request"}])
    p = _start_task(env)
    _close(p, "--outcome", "accepted")
    assert ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")[0]["outcome"] == "accepted"


def test_report_shows_checks_in_one_line(env, capsys):
    p = _start_task(env)
    _close(p, "--outcome", "accepted", "--check", GOOD_CHECK)
    capsys.readouterr()
    ladder.cmd_report(p.parse_args(["report"]))
    assert f"      checks: {GOOD_CHECK}" in capsys.readouterr().out


def test_peak_context_is_max_per_call(env):
    """peak_context_tokens is the maximum per call (input + read cache + write cache), not a sum."""
    path = _write_transcript(env, AGENT)
    agg = ladder.parse_transcript(path)
    # m1: 2 + 1000 + 100 = 1102 (counted once); m2: 3 + 0 + 0 = 3
    assert agg["peak_context_tokens"] == 1102
    rec = ladder.new_record(AGENT, "434", "hooks", 2, "haiku", "medium")
    assert ladder.collect_one(rec) is True
    assert rec["auto"]["peak_context_tokens"] == 1102


def _usage_transcript(tmp, agent_id, usages):
    """Subagent transcript: one assistant line per usage (message ids m1, m2, ...)."""
    sub = tmp / "projects" / "proj" / "sess" / "subagents"
    sub.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "user", "timestamp": "2026-12-05T10:00:00.000Z", "message": {"role": "user", "content": "task"}}]
    for i, u in enumerate(usages, 1):
        rows.append({"type": "assistant", "timestamp": f"2026-12-05T10:00:{i:02d}.000Z",
                     "message": {"id": f"m{i}", "content": [{"type": "text", "text": "ok"}], "usage": u}})
    # a repeat of the m1 line (streaming) with the same usage - counted once
    if rows[1:]:
        rows.append(dict(rows[1]))
    path = sub / f"agent-{agent_id}.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def test_call_size_metrics(env):
    """first_call_tokens, calls_under_100k(+share), avg_context_tokens by API calls."""
    usages = [
        {"input_tokens": 5, "cache_read_input_tokens": 20000, "cache_creation_input_tokens": 0},       # 20005
        {"input_tokens": 1, "cache_read_input_tokens": 150000, "cache_creation_input_tokens": 0},     # 150001
        {"input_tokens": 2, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 50000},      # 50002
        {"input_tokens": 0, "cache_read_input_tokens": 99999, "cache_creation_input_tokens": 0},      # 99999
    ]
    agg = ladder.parse_transcript(_usage_transcript(env, AGENT, usages))
    assert agg["api_calls"] == 4
    assert agg["first_call_tokens"] == 20005
    assert agg["calls_under_100k"] == 3          # 20005, 50002, 99999; 150001 is not counted
    assert agg["calls_under_100k_share"] == 0.75
    assert agg["avg_context_tokens"] == round((20005 + 150001 + 50002 + 99999) / 4) == 80002
    assert agg["peak_context_tokens"] == 150001


def test_call_size_metrics_without_calls_and_old_attempt(env):
    """Without calls the new fields are zero; an attempt without a transcript (old) does not fail and does not fill auto."""
    agg = ladder.parse_transcript(_usage_transcript(env, AGENT, []))
    assert agg["api_calls"] == 0 and agg["first_call_tokens"] == 0 and agg["avg_context_tokens"] == 0
    rec = ladder.new_record("ffffffffffffffff", "372", "hooks", 2, "haiku", "medium")
    assert ladder.collect_one(rec) is False
    assert "auto" not in rec or not rec.get("auto")


def test_report_marks_bloated_context_and_economy(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "ORCH_PROJECT", env / "orch_proj")
    ladder.LIVE_DIR.mkdir(parents=True, exist_ok=True)
    big = {"peak_context_tokens": ladder.CONTEXT_WARN_TOKENS + 1}
    small = {"peak_context_tokens": 1000}
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl", [
        {"attempt": AGENT, "task": "434", "class": "hooks", "step": 2, "model": "haiku", "effort": "medium",
         "outcome": "accepted", "auto": big, "economy": "no excess: one attempt without rebuilds"},
        {"attempt": AGENT2, "task": "391", "class": "hooks", "step": 1, "model": "haiku", "effort": "low",
         "outcome": "accepted", "auto": small},
    ])
    capsys.readouterr()
    ladder.main(["report"])
    out = capsys.readouterr().out
    assert out.count("context bloated") == 1
    assert "economy: no excess: one attempt without rebuilds" in out
    assert "economy: not recorded" in out


def test_context_threshold_comes_from_config():
    """The threshold is the key ladder.context_warn_tokens (default 300000)."""
    assert ladder.CONTEXT_WARN_TOKENS == ladder._CFG.get("ladder.context_warn_tokens") == 300000


def test_start_rejects_unknown_class(env):
    p = ladder.build_parser()
    with pytest.raises(SystemExit):
        ladder.cmd_start(p.parse_args(["start", "--attempt", "q", "--task", "1", "--class", "nope", "--step", "1",
                                       "--model", "haiku", "--effort", "low"]))


def test_step_table():
    assert ladder.step_of("haiku", "low") == 1
    assert ladder.step_of("haiku", "max") == 5
    assert ladder.step_of("sonnet", "high") == 8
    assert ladder.step_of("claude-opus-5-5", "max") == 15
    assert ladder.step_of("fable", "high") is None
    assert ladder.step_of("haiku", "ultra") is None


# ---------- Stop ----------

def _running_record(aid):
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl",
                       [ladder.new_record(aid, "367", "hooks", 1, "haiku", "low")])


def test_stop_blocks_once_when_board_says_merged(env, capsys):
    _write_transcript(env, AGENT, finished=True)
    _running_record(AGENT)
    ladder.BOARD.write_text(f"| 367 task | agent {AGENT} | MERGED 1234abcd |\n", encoding="utf-8")
    ladder.hook_stop({})
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block" and AGENT in out["reason"]
    assert "--economy" in out["reason"]  # a sample command with the economy note
    ladder.hook_stop({})  # the second time - already blocked
    assert capsys.readouterr().out == ""


def test_stop_loop_safe_and_no_block_when_unfinished(env, capsys):
    _write_transcript(env, AGENT, finished=False)
    _running_record(AGENT)
    ladder.BOARD.write_text(f"| 367 | agent {AGENT} | MERGED |\n", encoding="utf-8")
    ladder.hook_stop({"stop_hook_active": True})
    ladder.hook_stop({})  # the agent has not finished - no block
    assert capsys.readouterr().out == ""


def test_stop_without_board_uses_age(env, capsys):
    path = _write_transcript(env, AGENT, finished=True)
    _running_record(AGENT)
    meta = path.with_name(f"agent-{AGENT}.meta.json")
    ladder.hook_stop({})                      # fresh finished without a board - stay silent for now
    assert capsys.readouterr().out == ""
    old = time.time() - 3600
    os.utime(meta, (old, old))
    ladder.hook_stop({})
    assert "block" in capsys.readouterr().out


def test_hook_fail_open_on_bad_stdin(env, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    ladder.run_hook("hook-pre")               # must not fail and must not print
    assert capsys.readouterr().out == ""


def test_settings_wire_hooks():
    cfg = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))  # the plugin: wiring in hooks.json
    flat = json.dumps(cfg["hooks"], ensure_ascii=False)
    assert "ladder.py hook-pre" in flat
    assert "ladder.py hook-post" in flat
    assert "ladder.py hook-stop" in flat


# ---------- live storage and snapshot in docs/ ----------

def _tree(d):
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()}


def test_hooks_do_not_touch_docs(env, capsys):
    docs = ladder.LADDER_DIR
    before = _tree(docs)
    _write_transcript(env, AGENT, finished=True)
    ladder.hook_post({"tool_name": "Agent",
                      "tool_input": {"prompt": "LADDER: task=104 class=hooks step=1",
                                     "model": "haiku", "effort": "low"},
                      "tool_response": {"agentId": AGENT}})
    ladder.BOARD.write_text(f"| 367 | агент {AGENT} | ВЛИТО 1234abcd |\n", encoding="utf-8")  # RU board row: contract
    ladder.hook_stop({})
    assert _tree(docs) == before
    live = ladder.read_jsonl(ladder.LIVE_DIR / "attempts.jsonl")
    assert len(live) == 1 and live[0]["auto"]["api_calls"] == 2
    assert "block" in capsys.readouterr().out


def test_snapshot_copies_live_files_to_docs(env, capsys):
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl",
                       [ladder.new_record(AGENT, "367", "hooks", 1, "haiku", "low")])
    ladder.cmd_snapshot(None)
    assert (ladder.LADDER_DIR / "attempts.jsonl").read_bytes() == \
        (ladder.LIVE_DIR / "attempts.jsonl").read_bytes()
    assert not (ladder.LADDER_DIR / "baseline.jsonl").exists()  # no live baseline - no snapshot of it


def _orch_session(tmp):
    """Synthetic orchestrator session: notification of agent A -> turn; a user message -> turn; notification of B -> turn.
    Streaming: a line with the same message.id is repeated and must not double the usage."""
    proj = tmp / "orch_proj"
    proj.mkdir()
    u_a = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 10000, "output_tokens": 500}
    u_b = {"input_tokens": 200, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 0, "output_tokens": 100}
    u_c = {"input_tokens": 50, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 2000, "output_tokens": 30}

    def asst(mid, usage, model, ts):
        return {"type": "assistant", "timestamp": ts,
                "message": {"id": mid, "model": model, "content": [{"type": "text", "text": "x"}], "usage": usage}}

    rows = [
        {"type": "user", "message": {"role": "user", "content": f"<task-notification><task-id>{AGENT}</task-id></task-notification>"}},
        asst("m1", u_a, "claude-opus-5-5", "2026-12-01T10:00:00Z"),
        asst("m1", u_a, "claude-opus-5-5", "2026-12-01T10:00:01Z"),  # the same reply from the stream
        {"type": "user", "message": {"role": "user", "content": "continue"}},
        asst("m2", u_b, "claude-sonnet-5-5", "2026-12-02T09:00:00Z"),
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        asst("m2b", u_c, "claude-haiku-5-5", "2026-12-02T09:05:00Z"),  # continuation of the user turn, not a new turn
        {"type": "user", "message": {"role": "user", "content": f"<task-notification><task-id>{AGENT2}</task-id></task-notification>"}},
        asst("m3", u_c, "claude-opus-5-5", "2026-12-02T12:30:00Z"),
    ]
    path = proj / "sess-orch.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


AGENT2 = "b2c3d4e5f6071829"


def test_orch_attributes_turns_and_sums_tokens(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "ORCH_PROJECT", env / "orch_proj")
    path = _orch_session(env)
    ladder.LIVE_DIR.mkdir(parents=True, exist_ok=True)
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl", [
        {"attempt": AGENT, "task": "367"}, {"attempt": AGENT2, "task": "391"}])
    capsys.readouterr()
    assert ladder.main(["orch", "--session", str(path)]) == 0
    out = {r["task"]: r for r in ladder.read_jsonl(ladder.LIVE_DIR / "orch.jsonl")}
    # turn 1: notification of agent 367; the repeated stream line does not double the usage
    assert out["367"]["turns"] == 1
    assert out["367"]["input_tokens"] == 1000 and out["367"]["cache_read_tokens"] == 10000
    assert out["367"]["output_tokens"] == 500
    assert out["367"]["cost_usd"] == pytest.approx(0.016)  # opus: 1000*4 + 10000*0.2 + 500*20, per 1M
    # turn 2: a user message, its continuation (tool_result) is part of the same turn
    assert out[ladder.GENERAL]["turns"] == 2
    assert out[ladder.GENERAL]["input_tokens"] == 250
    assert out[ladder.GENERAL]["notified"] is False
    # turn 3: notification of agent 391
    assert out["391"]["turns"] == 1 and out["391"]["notified"] is True
    assert out["391"]["cache_read_tokens"] == 2000
    printed = capsys.readouterr().out
    assert "period" in printed and "367 | 1 | 2026-12-01 10:00 - 2026-12-01 10:00 |" in printed
    assert out[ladder.GENERAL]["first"] == "2026-12-02T09:00:00Z"
    assert out[ladder.GENERAL]["last"] == "2026-12-02T09:05:00Z"


def test_orch_prices_fable_and_default_session_is_largest(env, monkeypatch, capsys):
    proj = env / "orch_proj"
    proj.mkdir()
    small = proj / "small.jsonl"
    big = proj / "big.jsonl"
    small.write_text("{}\n", encoding="utf-8")
    big.write_text("{}\n" * 50, encoding="utf-8")
    monkeypatch.setattr(ladder, "ORCH_PROJECT", proj)
    assert ladder.pick_orch_session() == big
    u = {"input_tokens": 1000, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 1000000,
         "output_tokens": 100}
    rows = [{"type": "assistant", "timestamp": "2026-12-02T10:00:00Z",
             "message": {"id": "f1", "model": "claude-fable-5-2", "content": [], "usage": u}}]
    big.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    ladder.LIVE_DIR.mkdir(parents=True, exist_ok=True)
    ladder.main(["orch"])
    (row,) = ladder.read_jsonl(ladder.LIVE_DIR / "orch.jsonl")
    # 1000*8 + 1000*10 + 1000000*0.20 + 100*40, per 1M
    assert row["cost_usd"] == pytest.approx((1000 * 8 + 1000 * 10 + 1000000 * 0.20 + 100 * 40) / 1e6, abs=1e-4)
    assert row["unknown_model_turns"] == 0


def test_report_adds_orch_summary(env, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "ORCH_PROJECT", env / "orch_proj")
    ladder.LIVE_DIR.mkdir(parents=True, exist_ok=True)
    ladder.write_jsonl(ladder.LIVE_DIR / "attempts.jsonl", [{"attempt": AGENT, "task": "367"}, {"attempt": AGENT2, "task": "391"}])
    ladder.main(["orch", "--session", str(_orch_session(env))])
    (ladder.LIVE_DIR / "attempts.jsonl").unlink()  # report reads the attempts; the orchestrator line does not depend on them
    capsys.readouterr()
    ladder.main(["report"])
    line = [x for x in capsys.readouterr().out.splitlines() if x.startswith("orchestrator:")]
    assert line and "turns 4" in line[0] and "of which by agent notifications 2 turns" in line[0]
