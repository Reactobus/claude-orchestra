"""Tests of the SessionStart hint about auto-update of the plugin's marketplace (doctor.autoupdate_hint).

The hint is read-only: it reads ~/.claude/settings.json, <project>/.claude/settings.json and settings.local.json.
Installed from the marketplace cache, the plugin root is .../plugins/cache/<marketplace>/<plugin>/<ver>.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
DOCTOR = PLUGIN / "hooks" / "impl" / "doctor.py"
MARK = "auto-update of marketplace 'claude-orchestra' is off"


def make_install(base: Path) -> Path:
    """A copy of the plugin's hooks/impl under the cache path of an installed plugin."""
    root = base / "plugins" / "cache" / "claude-orchestra" / "orchestra-kit" / "0.10.5"
    shutil.copytree(PLUGIN / "hooks" / "impl", root / "hooks" / "impl")
    (root / "hooks" / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")
    return root


def settings(path: Path, auto_update) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"source": {"source": "github", "repo": "Reactobus/claude-orchestra"}}
    if auto_update is not None:
        entry["autoUpdate"] = auto_update
    path.write_text(json.dumps({"extraKnownMarketplaces": {"claude-orchestra": entry}}), encoding="utf-8")


def run(plugin: Path, project: Path, user: Path, source: str = "startup"):
    env = dict(os.environ, CLAUDE_PLUGIN_ROOT=str(plugin), CLAUDE_PROJECT_DIR=str(project),
               DOCTOR_USER_SETTINGS=str(user), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, str(plugin / "hooks" / "impl" / "doctor.py"), "--hook"],
                          input=json.dumps({"source": source}), capture_output=True, encoding="utf-8",
                          errors="replace", env=env)


@pytest.fixture
def env(tmp_path):
    plugin = make_install(tmp_path / "home" / ".claude")
    project = tmp_path / "proj"
    (project / ".claude").mkdir(parents=True)
    # a project with class starts has no ladder warnings (0.10.62), so the silence checks below test the autoupdate hint only
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"ladder": {"class_start": {"docs": 1}}}), encoding="utf-8")
    user = tmp_path / "home" / ".claude" / "settings.json"
    return plugin, project, user


def test_off_gives_one_line_in_context_and_system_message(env):
    plugin, project, user = env
    settings(project / ".claude" / "settings.json", None)
    before = (project / ".claude" / "settings.json").read_bytes()
    res = run(plugin, project, user)
    assert res.returncode == 0
    out = json.loads(res.stdout)
    assert MARK in out["systemMessage"]
    assert "\n" not in out["systemMessage"]
    assert MARK in out["hookSpecificOutput"]["additionalContext"]
    assert "https://github.com/Reactobus/claude-orchestra#turn-on-auto-update" in out["systemMessage"]
    assert (project / ".claude" / "settings.json").read_bytes() == before  # settings are never changed


@pytest.mark.parametrize("where", ["user", "project", "local"])
def test_true_in_any_file_is_silent(env, where):
    plugin, project, user = env
    path = {"user": user,
            "project": project / ".claude" / "settings.json",
            "local": project / ".claude" / "settings.local.json"}[where]
    settings(path, True)
    res = run(plugin, project, user)
    assert res.returncode == 0
    assert res.stdout.strip() == ""


def test_broken_json_is_silent(env):
    plugin, project, user = env
    (project / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    res = run(plugin, project, user)
    assert res.returncode == 0
    assert res.stdout.strip() == ""


def test_broken_user_settings_is_silent(env):
    plugin, project, user = env
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("[oops", encoding="utf-8")
    res = run(plugin, project, user)
    assert res.returncode == 0
    assert res.stdout.strip() == ""


def test_config_switch_off_is_silent(env):
    plugin, project, user = env
    (project / ".claude" / "orchestra.json").write_text(
        json.dumps({"doctor": {"autoupdate_hint": False}, "ladder": {"class_start": {"docs": 1}}}), encoding="utf-8")
    res = run(plugin, project, user)
    assert res.returncode == 0
    assert res.stdout.strip() == ""


def test_after_compaction_is_silent(env):
    plugin, project, user = env
    res = run(plugin, project, user, source="compact")
    assert res.returncode == 0
    assert res.stdout.strip() == ""


def test_not_installed_from_cache_is_silent(env, tmp_path):
    _plugin, project, user = env
    dev_copy = tmp_path / "dev" / "claude-orchestra"
    shutil.copytree(PLUGIN / "hooks" / "impl", dev_copy / "hooks" / "impl")
    (dev_copy / "hooks" / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")
    res = run(dev_copy, project, user)
    assert res.returncode == 0
    assert res.stdout.strip() == ""
