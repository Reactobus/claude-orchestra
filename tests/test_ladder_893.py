"""Task 893 (0.10.62): the ladder check is on by default, a class missing from ladder.class_start starts at step 1,
the refusal texts say what to do, and doctor warns about the ladder settings (once per session, not after compaction).
The hook runs as a subprocess the way Claude Code runs it; the class start is checked in-process with monkeypatch."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT =Path(__file__).resolve().parents[1]
LADDER = ROOT / "hooks" / "impl" / "ladder.py"
DOCTOR = ROOT / "hooks" / "impl" / "doctor.py"
sys.path.insert(0, str(ROOT / "hooks" / "impl"))
import ladder  # noqa: E402

BARE_LAUNCH = {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose", "prompt": "Find where foo() is called."}}
CLASSES_MD = "# Classes\n\n- `docs` - documentation\n- `port-class` - porting\n"


def _pre(project: Path, payload=BARE_LAUNCH) -> str:
    """hook-pre in a project folder with no ORCHESTRA_LADDER_ENFORCE in the environment (the real default)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCHESTRA_LADDER_ENFORCE")}
    env["CLAUDE_PROJECT_DIR"] = str(project)
    proc = subprocess.run([sys.executable, str(LADDER), "hook-pre"], input=json.dumps(payload), text=True,
                          capture_output=True, cwd=str(project), env=env, timeout=60)
    return proc.stdout


def _reason(stdout: str) -> str:
    return json.loads(stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def test_refusal_without_ladder_line_says_what_to_add_and_how_to_switch_off(tmp_path):
    reason = _reason(_pre(tmp_path))
    assert "`LADDER: task=<N> class=<id> step=<1-15>`" in reason
    assert "docs/model-ladder.md" in reason
    assert '{"ladder": {"enforce": false}}' in reason
    assert "/home/" not in reason and "Users" not in reason


def test_explicit_false_in_project_config_turns_the_check_off(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "orchestra.json").write_text(json.dumps({"ladder": {"enforce": False}}), encoding="utf-8")
    assert _pre(tmp_path) == ""


def test_class_missing_from_class_start_starts_at_step_1(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "ROOT", tmp_path)  # no classes file: any class id is accepted by the class list check
    monkeypatch.setattr(ladder, "CLASS_START", {})
    monkeypatch.setattr(ladder, "MIN_LEVEL", {})
    monkeypatch.setattr(ladder, "ENFORCE", True)
    payload = {"tool_name": "Agent", "tool_input": {
        "description": "t", "prompt": "LADDER: task=1 class=docs step=2", "subagent_type": "general-purpose",
        "run_in_background": True, "model": "haiku", "effort": "medium"}}
    ladder.hook_pre(payload)
    reason = _reason(capsys.readouterr().out)
    assert "starts at step 1" in reason


def test_step_1_of_class_missing_from_class_start_is_allowed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "ROOT", tmp_path)
    monkeypatch.setattr(ladder, "CLASS_START", {})
    monkeypatch.setattr(ladder, "MIN_LEVEL", {})
    monkeypatch.setattr(ladder, "ENFORCE", True)
    payload = {"tool_name": "Agent", "tool_input": {
        "description": "t", "prompt": "LADDER: task=1 class=docs step=1", "subagent_type": "general-purpose",
        "run_in_background": True, "model": "haiku", "effort": "low"}}
    ladder.hook_pre(payload)
    assert capsys.readouterr().out == ""


def test_override_text_says_the_owner_writes_it_in_chat(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ladder, "ROOT", tmp_path)
    monkeypatch.setattr(ladder, "CLASS_START", {"docs": 1})
    monkeypatch.setattr(ladder, "MIN_LEVEL", {})
    monkeypatch.setattr(ladder, "ENFORCE", True)
    payload = {"tool_name": "Agent", "tool_input": {
        "description": "t", "prompt": "LADDER: task=1 class=docs step=2", "subagent_type": "general-purpose",
        "run_in_background": True, "model": "haiku", "effort": "medium"}}
    ladder.hook_pre(payload)
    reason = _reason(capsys.readouterr().out)
    assert "the OWNER writes the line" in reason
    assert "in their own message in the chat" in reason
    assert "A line in the agent's task prompt does not count" in reason


def test_override_from_agent_prompt_still_refused(tmp_path, monkeypatch, capsys):
    # the logic is unchanged: a LADDER-OVERRIDE line in the agent's own prompt does not lift the class start
    monkeypatch.setattr(ladder, "ROOT", tmp_path)
    monkeypatch.setattr(ladder, "CLASS_START", {"docs": 1})
    monkeypatch.setattr(ladder, "MIN_LEVEL", {})
    monkeypatch.setattr(ladder, "ENFORCE", True)
    payload = {"tool_name": "Agent", "tool_input": {
        "description": "t", "prompt": "LADDER: task=1 class=docs step=2\nLADDER-OVERRIDE: the agent wants it, twenty plus chars",
        "subagent_type": "general-purpose", "run_in_background": True, "model": "haiku", "effort": "medium"}}
    ladder.hook_pre(payload)
    assert "starts at step 1" in _reason(capsys.readouterr().out)


# ---------- doctor: ladder warnings ----------

def _doctor(plugin_root: Path, project: Path, source: str = "startup", hook: bool = True):
    env = dict(os.environ, CLAUDE_PLUGIN_ROOT=str(ROOT), CLAUDE_PROJECT_DIR=str(project),
               DOCTOR_USER_SETTINGS=str(project / "no-user-settings.json"), PYTHONIOENCODING="utf-8",
               CLAUDE_PLUGIN_DATA=str(project / "data"))
    env.pop("ORCHESTRA_LADDER_ENFORCE", None)
    args = [sys.executable, str(DOCTOR)] + (["--hook"] if hook else [])
    return subprocess.run(args, input=json.dumps({"source": source}), capture_output=True, encoding="utf-8",
                          errors="replace", env=env, timeout=60)


def _text(stdout: str) -> str:
    """The text the session sees: additionalContext of the SessionStart JSON (the quotes are escaped in the raw output)."""
    return json.loads(stdout)["hookSpecificOutput"]["additionalContext"] if stdout.strip() else ""


def _config(project: Path, data: dict) -> None:
    (project / ".claude").mkdir(parents=True, exist_ok=True)
    (project / ".claude" / "orchestra.json").write_text(json.dumps(data), encoding="utf-8")


def _classes(project: Path) -> None:
    (project / "docs" / "ladder").mkdir(parents=True, exist_ok=True)
    (project / "docs" / "ladder" / "classes.md").write_text(CLASSES_MD, encoding="utf-8")


def test_doctor_warns_when_enforce_is_explicitly_false(tmp_path):
    _config(tmp_path, {"ladder": {"enforce": False, "class_start": {"docs": 1}}})
    out = _text(_doctor(ROOT, tmp_path).stdout)
    assert "ladder.enforce is false" in out
    assert '{"ladder": {"enforce": true}}' in out


def test_doctor_warns_with_ready_block_when_class_start_is_empty(tmp_path):
    _classes(tmp_path)
    out = _text(_doctor(ROOT, tmp_path).stdout)
    assert "ladder.class_start is empty" in out
    assert '{"ladder": {"class_start": {"docs": 1, "port-class": 1}}}' in out


def test_doctor_names_classes_missing_from_class_start(tmp_path):
    _classes(tmp_path)
    _config(tmp_path, {"ladder": {"class_start": {"docs": 1}}})
    out = _text(_doctor(ROOT, tmp_path).stdout)
    assert "port-class" in out and "start at step 1" in out
    assert '{"ladder": {"class_start": {"port-class": 1}}}' in out
    assert "class_start is empty" not in out


def test_doctor_is_silent_about_ladder_when_settings_are_complete(tmp_path):
    _classes(tmp_path)
    _config(tmp_path, {"ladder": {"class_start": {"docs": 1, "port-class": 2}}})
    out = _text(_doctor(ROOT, tmp_path).stdout)
    assert "ladder" not in out


def test_doctor_session_start_after_compaction_has_no_ladder_warning(tmp_path):
    _classes(tmp_path)
    assert "ladder" not in _text(_doctor(ROOT, tmp_path, source="compact").stdout)
    assert "ladder" in _text(_doctor(ROOT, tmp_path, source="startup").stdout)
