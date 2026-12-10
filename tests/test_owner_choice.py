# ruff: noqa: E501  (long lines here are transcript JSON strings and prompts)
"""LADDER-OWNER-CHOICE lifts only the model, effort and step checks (the class list and ladder.min_level stay),
and a model named inside quotes, pasted_content or a quote line is not the owner's order. Synthetic transcripts only."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ladder_hook_494b", ROOT / "hooks" / "impl" / "ladder.py")
ladder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ladder)

CHOICE = "\nLADDER-OWNER-CHOICE: the owner chose run as the user said"
# a refusal: fable at high is step 15, the prompt says step 1
MISMATCH_PROMPT = "LADDER: task=101 class=hooks step=1\nDo the work."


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


def _ask_call(qid):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": qid, "name": "AskUserQuestion", "input": {}}]}}


def _answer(qid):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": qid, "content": "run as the user said"}]}}


def _transcript(tmp_path, entries):
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")
    return str(path)


def _pre(capsys, transcript, prompt, model="fable", effort="high", mode="default"):
    data = {"tool_name": "Agent", "tool_input": {"description": "t", "prompt": prompt, "subagent_type": "general-purpose",
            "run_in_background": True, "model": model, "effort": effort},
            "transcript_path": transcript, "permission_mode": mode}
    ladder.hook_pre(data)
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"] if out else None


# --- the choice lifts model, effort and step checks only

def test_choice_lifts_the_step_mismatch(env, capsys):
    t = _transcript(env, [_owner("Fable high"), _ask_call("q1"), _answer("q1")])
    assert _pre(capsys, t, MISMATCH_PROMPT + CHOICE) is None


def test_choice_does_not_lift_the_class_list(env, capsys):
    t = _transcript(env, [_owner("Fable high"), _ask_call("q1"), _answer("q1")])
    prompt = "LADDER: task=101 class=unknown step=15\nDo the work." + CHOICE
    assert _pre(capsys, t, prompt)["permissionDecision"] == "deny"


def test_choice_does_not_lift_ladder_min_level(env, capsys, monkeypatch):
    monkeypatch.setattr(ladder, "MIN_LEVEL", {"hooks": 10})
    t = _transcript(env, [_owner("Haiku low"), _ask_call("q1"), _answer("q1")])
    prompt = "LADDER: task=101 class=hooks step=5\nDo the work." + CHOICE
    d = _pre(capsys, t, prompt, model="haiku", effort="low")
    assert d["permissionDecision"] == "deny"
    assert "ladder.min_level" in d["permissionDecisionReason"]


def test_choice_does_not_lift_the_missing_line(env, capsys):
    t = _transcript(env, [_owner("Fable high"), _ask_call("q1"), _answer("q1")])
    assert _pre(capsys, t, "Do the work." + CHOICE)["permissionDecision"] == "deny"


# --- a model named in quotes, pasted content or a quote line is not an order

def test_model_in_quotes_is_deny(env, capsys):
    t = _transcript(env, [_owner("Ответ модели: «Fable high» подойдёт")])
    assert _pre(capsys, t, MISMATCH_PROMPT)["permissionDecision"] == "deny"


def test_model_in_straight_double_quotes_is_deny(env, capsys):
    t = _transcript(env, [_owner('Запусти "fable" на high')])
    assert _pre(capsys, t, MISMATCH_PROMPT)["permissionDecision"] == "deny"


def test_model_in_backticks_is_deny(env, capsys):
    t = _transcript(env, [_owner("Use `fable` at high")])
    assert _pre(capsys, t, MISMATCH_PROMPT)["permissionDecision"] == "deny"


def test_model_in_pasted_content_is_deny(env, capsys):
    t = _transcript(env, [_owner('<pasted_content id="1">Fable high is step 15</pasted_content>')])
    assert _pre(capsys, t, MISMATCH_PROMPT)["permissionDecision"] == "deny"


def test_model_outside_quotes_next_to_a_quote_line_is_an_order(env, capsys):
    # 0.10.46: the owner's last message names the model outside quotes - an explicit order, the launch passes
    t = _transcript(env, [_owner("> Opus said the step is fine\n\nRun it on Fable high")])
    assert _pre(capsys, t, MISMATCH_PROMPT) is None


def test_model_only_in_a_quote_line_is_deny(env, capsys):
    t = _transcript(env, [_owner("> Fable high was the agent's answer")])
    assert _pre(capsys, t, MISMATCH_PROMPT)["permissionDecision"] == "deny"
