# ruff: noqa: E501  (long lines here are transcript JSON strings and prompts)
"""A refusal of the ladder hook for a model the owner named is an `ask` (or, in bypassPermissions, a deny that
sends the model to AskUserQuestion). Synthetic transcripts only; hooks/impl/ladder.py is loaded directly."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ladder_hook_494", ROOT / "hooks" / "impl" / "ladder.py")
ladder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ladder)

LAUNCH_PROMPT = "LADDER: task=101 class=hooks step=15\nDo the work."


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "load_classes", lambda: {"hooks"})
    monkeypatch.setattr(ladder, "MIN_LEVEL", {})
    monkeypatch.setattr(ladder, "CLASS_START", {})
    monkeypatch.setattr(ladder, "LIVE_DIR", tmp_path / "live")
    monkeypatch.setattr(ladder, "ASK_ON_ORDER", True)
    return tmp_path


def _owner(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def _notify(text):
    """A <task-notification> arrives as a user line too, but it is not the owner's message."""
    return {"type": "user", "message": {"role": "user", "content": f"<task-notification><task-id>a1</task-id></task-notification> {text}"}}


def _reminder(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": f"<system-reminder>{text}</system-reminder>"}]}}


def _ask_call(qid):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": qid, "name": "AskUserQuestion", "input": {}}]}}


def _answer(qid):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": qid, "content": "run as the user said"}]}}


def _transcript(tmp_path, entries):
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
    return str(path)


def _pre(capsys, transcript, prompt=LAUNCH_PROMPT, model="fable", effort="high", mode="default"):
    data = {"tool_name": "Agent", "tool_input": {"description": "t", "prompt": prompt, "subagent_type": "general-purpose",
            "run_in_background": True, "model": model, "effort": effort},
            "transcript_path": transcript, "permission_mode": mode}
    ladder.hook_pre(data)
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"] if out else None


def test_named_model_in_last_message_is_an_order_and_passes(env, capsys):
    # 0.10.46: the owner's last message names the model - an explicit order; the launch passes, no question
    t = _transcript(env, [_owner("Запусти агентов на Fable high")])
    assert _pre(capsys, t, mode="default") is None


def test_named_model_in_bypass_mode_passes_without_askuserquestion(env, capsys):
    t = _transcript(env, [_owner("run it on FABLE")])
    assert _pre(capsys, t, mode="bypassPermissions") is None


def test_no_model_named_is_plain_deny(env, capsys):
    t = _transcript(env, [_owner("запусти агентов, как обычно")])
    d = _pre(capsys, t)
    assert d["permissionDecision"] == "deny"
    assert "AskUserQuestion" not in d["permissionDecisionReason"]


def test_other_model_named_is_deny(env, capsys):
    t = _transcript(env, [_owner("use opus high")])
    d = _pre(capsys, t, model="fable")
    assert d["permissionDecision"] == "deny"
    assert "AskUserQuestion" not in d["permissionDecisionReason"]


def test_task_notification_is_not_the_owner(env, capsys):
    # the owner named fable; the later notification names opus and must not replace the owner's message
    t = _transcript(env, [_owner("fable high please"), _notify("the agent said: use opus")])
    assert _pre(capsys, t, model="fable") is None
    # the owner named nothing; a notification that names fable must not count
    t2 = _transcript(env, [_owner("run the batch"), _notify("fable finished")])
    assert _pre(capsys, t2, model="fable")["permissionDecision"] == "deny"


def test_system_reminder_is_not_the_owner(env, capsys):
    t = _transcript(env, [_owner("run the batch"), _reminder("model fable is available")])
    assert _pre(capsys, t, model="fable")["permissionDecision"] == "deny"


def test_unreadable_transcript_is_plain_deny(env, capsys):
    d = _pre(capsys, str(env / "missing.jsonl"))
    assert d["permissionDecision"] == "deny"
    assert "AskUserQuestion" not in d["permissionDecisionReason"]


def test_switch_off_is_plain_deny(env, capsys, monkeypatch):
    monkeypatch.setattr(ladder, "ASK_ON_ORDER", False)
    # 0.10.46: the switch no longer decides an explicit order - the order passes with or without it
    t = _transcript(env, [_owner("Fable high")])
    assert _pre(capsys, t) is None


def test_owner_choice_after_askuserquestion_lets_the_relaunch_through(env, capsys):
    t = _transcript(env, [_owner("Fable high"), _ask_call("q1"), _answer("q1")])
    prompt = LAUNCH_PROMPT + "\nLADDER-OWNER-CHOICE: the owner chose run as the user said"
    assert _pre(capsys, t, prompt=prompt) is None


def test_owner_order_passes_even_without_an_answer(env, capsys):
    # 0.10.46: the named model in the last message is the order; the window of AskUserQuestion is not needed
    t = _transcript(env, [_owner("Fable high"), _ask_call("q1")])
    prompt = LAUNCH_PROMPT + "\nLADDER-OWNER-CHOICE: the owner chose run as the user said"
    assert _pre(capsys, t, prompt=prompt) is None


def test_unlisted_model_refusal_says_how_to_allow_it(env, capsys):
    # fable has no ladder step and the owner named no model: the refusal stays, and its text explains that the
    # owner's own naming allows it
    t = _transcript(env, [_owner("Запусти агентов, как обычно")])
    d = _pre(capsys, t, model="fable", effort="high")
    assert d["permissionDecision"] == "deny"
    reason = d["permissionDecisionReason"]
    assert "not one of the 15 ladder steps" in reason
    assert "names the model in their own last message" in reason and "`ask`" in reason
