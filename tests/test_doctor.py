"""Tests of doctor: duplication of hooks between the plugin and the project."""
import json
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
DOCTOR = PLUGIN / "hooks" / "impl" / "doctor.py"


def make_plugin(root: Path) -> None:
    (root / "hooks" / "impl").mkdir(parents=True)
    (root / "hooks" / "impl" / "ladder.py").write_text("# plugin\n", encoding="utf-8")
    hooks = {"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [
        {"type": "command", "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" ladder.py hook-pre'}]}]}}
    (root / "hooks" / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")


def make_project(root: Path, settings: dict, files: list[str] = ()) -> None:
    (root / ".claude" / "hooks").mkdir(parents=True)
    (root / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    for name in files:
        (root / ".claude" / "hooks" / name).write_text("# project\n", encoding="utf-8")


def run(plugin_root: Path, project: Path, *args: str):
    import os
    env = dict(os.environ, CLAUDE_PLUGIN_ROOT=str(plugin_root), CLAUDE_PROJECT_DIR=str(project),
               DOCTOR_USER_SETTINGS=str(project.parent / "no-user-settings.json"),
               PYTHONIOENCODING="utf-8")  # doctor output is UTF-8 regardless of the console encoding (cp1251 in tests)
    return subprocess.run([sys.executable, str(DOCTOR), *args], capture_output=True, encoding="utf-8",
                          errors="replace", env=env)


def test_clean_project_passes(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    make_project(project, {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/py.sh" self-learning.py'}]}]}})
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"ladder": {"class_start": {"docs": 1}}}), encoding="utf-8")
    r = run(plugin, project)
    assert r.returncode == 0, r.stdout
    assert "no duplicates" in r.stdout


def test_same_hook_same_event_matcher_is_duplicate(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    make_project(project, {"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [
        {"type": "command", "command": 'bash "${CLAUDE_PROJECT_DIR}/.claude/hooks/py.sh" ladder.py hook-pre'}]}]}})
    r = run(plugin, project)
    assert r.returncode == 1
    assert "ladder.py" in r.stdout and "twice" in r.stdout


def test_same_script_other_matcher_is_reported(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    make_project(project, {"hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": [
        {"type": "command", "command": "python ladder.py hook-pre"}]}]}})
    r = run(plugin, project)
    assert r.returncode == 1
    assert "ladder.py" in r.stdout


def test_project_file_duplicating_plugin_impl_is_reported(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    make_project(project, {}, files=["ladder.py"])
    r = run(plugin, project)
    assert r.returncode == 1
    assert ".claude/hooks/ladder.py" in r.stdout


def test_hyphen_and_underscore_names_are_the_same_script(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    (plugin / "hooks" / "impl" / "self_learning.py").write_text("# plugin\n", encoding="utf-8")
    make_project(project, {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/py.sh" self-learning.py'}]}]}})
    hooks = json.loads((plugin / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    hooks["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "run.sh self_learning.py"}]}]
    (plugin / "hooks" / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    r = run(plugin, project)
    assert r.returncode == 1
    assert "self-learning.py" in r.stdout or "self_learning.py" in r.stdout


def test_hook_mode_is_fail_open_and_prints_json_on_conflict(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    make_project(project, {"hooks": {"PreToolUse": [{"matcher": "Agent", "hooks": [
        {"type": "command", "command": "python ladder.py hook-pre"}]}]}})
    r = run(plugin, project, "--hook")
    assert r.returncode == 0
    data = json.loads(r.stdout)
    assert data["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "ladder.py" in data["hookSpecificOutput"]["additionalContext"]


def test_broken_settings_does_not_crash_hook(tmp_path):
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    make_plugin(plugin)
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    r = run(plugin, project, "--hook")
    assert r.returncode == 0


def test_plugin_hook_disabled_by_key_is_not_duplicate(tmp_path):
    """hooks.<name>=false in the project: the plugin hook is off, the declaration in the project does not duplicate it (0.7.8)."""
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    (plugin / "hooks" / "impl").mkdir(parents=True)
    (plugin / "hooks" / "impl" / "skill_advisor.py").write_text("# plugin" + chr(10), encoding="utf-8")
    hooks = {"hooks": {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" skill_advisor.py'}]}]}}
    (plugin / "hooks" / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    settings = {"hooks": {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/py.sh" skill_advisor.py'}]}]}}
    make_project(project, settings)
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"hooks": {"skill_advisor": False}}),
                                                        encoding="utf-8")
    r = run(plugin, project)
    assert "DUPLICATE" not in r.stdout + r.stderr
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"hooks": {"skill_advisor": True}}),
                                                        encoding="utf-8")
    r = run(plugin, project)
    assert "DUPLICATE: skill_advisor" in r.stdout + r.stderr


def test_project_file_with_plugin_hook_off_by_key_is_not_duplicate(tmp_path):
    """A file .claude/hooks/<name> with the same name as a plugin script that is switched off by the key hooks.<name>=false
    does not duplicate the hook (0.7.11: the project keeps its own copy, the plugin one is off)."""
    plugin = tmp_path / "plugin"
    project = tmp_path / "proj"
    (plugin / "hooks" / "impl").mkdir(parents=True)
    (plugin / "hooks" / "impl" / "self_learning.py").write_text("# plugin" + chr(10), encoding="utf-8")
    hooks = {"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" self_learning.py'}]}]}}
    (plugin / "hooks" / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    make_project(project, {"hooks": {}})
    (project / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    (project / ".claude" / "hooks" / "self-learning.py").write_text("# project" + chr(10), encoding="utf-8")
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"hooks": {"self_learning": False}}),
                                                        encoding="utf-8")
    r = run(plugin, project)
    assert "DUPLICATE" not in r.stdout + r.stderr
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"hooks": {"self_learning": True}}),
                                                        encoding="utf-8")
    r = run(plugin, project)
    assert "DUPLICATE: file .claude/hooks/self-learning.py" in r.stdout + r.stderr
