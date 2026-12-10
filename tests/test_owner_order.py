# ruff: noqa: E501  (long lines here are transcript JSON strings and prompts)
"""An explicit order of the owner lifts the ladder's model, effort, step and class-start checks (0.10.46).
The order is the owner's message that names the launch model and the task number of the LADDER line (any message in
the tail), or the owner's last message that names the model. A message the owner sent mid-turn counts as the owner's.
Quotes, pasted content and system reminders do not count. Synthetic transcripts only."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ladder_hook_601", ROOT / "hooks" / "impl" / "ladder.py")
ladder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ladder)

# step 13 = opus high (table: opus low 11 .. max 15)
LAUNCH_596 = "LADDER: task=596 class=hooks step=13\nFix it."
LAUNCH_596_BAD = "LADDER: task=596 class=hooks step=5\nFix it."


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "load_classes", lambda: {"hooks"})
    monkeypatch.setattr(ladder, "MIN_LEVEL", {})
    monkeypatch.setattr(ladder, "CLASS_START", {})
    monkeypatch.setattr(ladder, "LIVE_DIR", tmp_path / "live")
    monkeypatch.setattr(ladder, "ENFORCE", True)
    monkeypatch.setattr(ladder, "ASK_ON_ORDER", True)
    return tmp_path


def _owner(text):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def _midturn(text):
    """The owner's message sent while the agent works: a user line that starts with the transcript's marker."""
    return {"type": "user", "message": {"role": "user", "content": f"The user sent a new message while you were working: {text}"}}


def _queued(text):
    return {"type": "queue-operation", "operation": "enqueue", "content": text}


def _reminder(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": f"<system-reminder>{text}</system-reminder>"}]}}


def _transcript(tmp_path, entries):
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
    return str(path)


def _pre(capsys, transcript, prompt=LAUNCH_596, model="opus", effort="high", mode="default"):
    data = {"tool_name": "Agent", "tool_input": {"description": "t", "prompt": prompt, "subagent_type": "general-purpose",
            "run_in_background": True, "model": model, "effort": effort},
            "transcript_path": transcript, "permission_mode": mode}
    ladder.hook_pre(data)
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"] if out else None


def test_early_order_with_task_number_lifts_refusal(env, capsys):
    # (a) the order came several messages before the launch; the last two owner messages name no model
    t = _transcript(env, [_owner("исправление 596 потом на опус"), _owner("ок"), _owner("продолжай")])
    assert _pre(capsys, t, model="opus", effort="high") is None


def test_midturn_message_with_order_lifts_refusal(env, capsys):
    # (b) the owner's message sent in the middle of a turn, a user line
    t = _transcript(env, [_owner("запусти батч"), _midturn("я же сказал 596 на Opus")])
    assert _pre(capsys, t, model="opus", effort="high") is None


def test_queued_command_with_order_lifts_refusal(env, capsys):
    t = _transcript(env, [_owner("запусти батч"), _queued("596 на опус, high")])
    assert _pre(capsys, t, model="opus", effort="high") is None


def test_model_named_only_in_quote_or_pasted_is_still_refused(env, capsys):
    # (в) the model is named only in a quote and in pasted content: the refusal stays as before
    # step=5 does not match opus high (13): without an order the ladder refuses
    t = _transcript(env, [
        _owner("Агент написал: «596 на опус» - разберись"),
        _owner('<pasted_content>596 на опус</pasted_content>\nчто скажешь?'),
    ])
    d = _pre(capsys, t, prompt=LAUNCH_596_BAD, model="opus", effort="high")
    assert d is not None and d["permissionDecision"] == "deny"


def test_other_task_number_not_last_is_refused(env, capsys):
    # (г) the owner named opus for task 596 earlier; the launch is task 597 and the owner wrote after it
    t = _transcript(env, [_owner("исправление 596 потом на опус"), _owner("ок")])
    prompt = "LADDER: task=597 class=hooks step=5\nFix it."
    d = _pre(capsys, t, prompt=prompt, model="opus", effort="high")
    assert d is not None and d["permissionDecision"] == "deny"


def test_last_message_naming_model_still_lifts_without_task_number(env, capsys):
    # the owner's last message names the model (as before): no task number needed
    t = _transcript(env, [_owner("run the batch"), _owner("opus high, go")])
    assert _pre(capsys, t, model="opus", effort="high") is None


def test_order_lifts_step_mismatch_but_not_class_list(env, capsys, monkeypatch):
    # the order lifts the pair and step checks; a class that is not in the list is still refused
    monkeypatch.setattr(ladder, "load_classes", lambda: {"docs"})
    t = _transcript(env, [_owner("исправление 596 потом на опус")])
    d = _pre(capsys, t, prompt="LADDER: task=596 class=hooks step=5\nx", model="opus", effort="high")
    assert d is not None and "not in" in d["permissionDecisionReason"]


def test_order_does_not_lift_min_level(env, capsys, monkeypatch):
    monkeypatch.setattr(ladder, "MIN_LEVEL", {"hooks": 14})
    t = _transcript(env, [_owner("исправление 596 потом на опус")])
    d = _pre(capsys, t, model="opus", effort="high")
    assert d is not None and d["permissionDecision"] == "deny"
    assert "ladder.min_level" in d["permissionDecisionReason"]


def test_order_lifts_class_start(env, capsys, monkeypatch):
    monkeypatch.setattr(ladder, "CLASS_START", {"hooks": 1})
    t = _transcript(env, [_owner("исправление 596 потом на опус")])
    assert _pre(capsys, t, model="opus", effort="high") is None


def test_no_order_keeps_class_start_refusal(env, capsys, monkeypatch):
    monkeypatch.setattr(ladder, "CLASS_START", {"hooks": 1})
    t = _transcript(env, [_owner("запусти батч")])
    d = _pre(capsys, t, model="opus", effort="high")
    assert d is not None and d["permissionDecision"] == "deny"


def test_reminder_with_order_is_not_the_owner(env, capsys):
    t = _transcript(env, [_owner("запусти батч"), _reminder("596 на opus, high")])
    d = _pre(capsys, t, prompt=LAUNCH_596_BAD, model="opus", effort="high")
    assert d is not None and d["permissionDecision"] == "deny"


def test_order_quote_is_recorded_and_cut_to_120(env):
    long = "исправление 596 потом на опус " + "а" * 200
    t = _transcript(env, [_owner(long)])
    data = {"transcript_path": t}
    quote = ladder._order_quote(data, "opus", "596")
    assert quote is not None and len(quote) == 120 and quote.startswith("исправление 596 потом на опус")
