"""git clean without -f is refused when clean.requireForce is switched off in the same command or in the config (0.10.51).

The git default (requireForce on) is the guard; a dry run (-n) and reading or re-enabling the setting pass."""
import json
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

from config import load  # noqa: E402
import guard  # noqa: E402

BLOCKED_RUN = [
    "git -c clean.requireForce=false clean -dx",
    "git -c clean.requireforce=0 clean -dx",
    "git -c CLEAN.REQUIREFORCE=no clean -d -x",
    "git -c clean.requireForce= clean -dx",
    'git -c "clean.requireForce=off" clean -xd',
    "git -C repo -c clean.requireForce=false clean -dx",
    "git --config-env=clean.requireForce=MYVAR clean -dx",
    "git --config-env clean.requireForce=MYVAR clean -dx",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=clean.requireForce GIT_CONFIG_VALUE_0=false git clean -dx",
    "export GIT_CONFIG_KEY_0=clean.requireForce; export GIT_CONFIG_VALUE_0=0; git clean -dx",
    "GIT_CONFIG_PARAMETERS=\"'clean.requireForce'='false'\" git clean -dx",
    "$env:GIT_CONFIG_KEY_0 = 'clean.requireForce'; $env:GIT_CONFIG_VALUE_0 = 'false'; git clean -dx",
]
BLOCKED_CONFIG = [
    "git config clean.requireForce false",
    "git config --global clean.requireForce false",
    "git config --local clean.requireforce no",
    "git config --worktree clean.requireForce off",
    "git config --file x.cfg clean.requireForce false",
    'git config clean.requireForce ""',
    "git config clean.requireForce 0",
    "git config clean.requireForce false && git clean -dx",
]
ALLOWED = [
    "git clean -n -dx",
    "git clean --dry-run -dx",
    "git clean -nd",
    "git -c clean.requireForce=false clean -n -dx",
    "git clean -dx",
    "git -c clean.requireForce=true clean -dx",
    "git -c clean.requireForce clean -dx",
    "git -c user.name=x clean -dx",
    "GIT_CONFIG_KEY_0=core.foo GIT_CONFIG_VALUE_0=false git clean -dx",
    "git config clean.requireForce true",
    "git config --get clean.requireForce",
    "git config --unset clean.requireForce",
    "git config clean.requireForce",
    "git config --list",
]


def cfg(tmp_path: Path):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / "output" / "orchestrator").mkdir(parents=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({}), encoding="utf-8")
    return load(proj)


def test_clean_run_with_requireforce_off_blocked(tmp_path):
    c = cfg(tmp_path)
    for cmd in BLOCKED_RUN:
        ok, reason = guard.check(cmd, c)
        assert not ok and "clean" in reason, cmd


def test_config_switching_requireforce_off_blocked(tmp_path):
    c = cfg(tmp_path)
    for cmd in BLOCKED_CONFIG:
        ok, reason = guard.check(cmd, c)
        assert not ok and "clean.requireForce" in reason, cmd


def test_clean_dry_run_and_reenable_allowed(tmp_path):
    c = cfg(tmp_path)
    for cmd in ALLOWED:
        assert guard.check(cmd, c) == (True, ""), cmd


def test_clean_force_still_blocked(tmp_path):
    c = cfg(tmp_path)
    for cmd in ("git clean -fdx", "git -c clean.requireForce=false clean -fdx", "git clean -n -f -dx"):
        ok, reason = guard.check(cmd, c)
        assert not ok and "clean -f" in reason, cmd
