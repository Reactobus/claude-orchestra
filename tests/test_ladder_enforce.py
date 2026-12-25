"""The ladder.enforce switch: off by default (a new user is not blocked), on - hook-pre refuses a background launch
without a LADDER line. Runs hooks/impl/ladder.py as a subprocess, the way Claude Code runs it."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LADDER = ROOT / "hooks" / "impl" / "ladder.py"
BARE_LAUNCH = {"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose", "prompt": "Find where foo() is called."}}


def _run_pre(tmp_path, enforce):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCHESTRA_LADDER_ENFORCE")}
    env["CLAUDE_PROJECT_DIR"] = str(tmp_path)
    if enforce is not None:
        env["ORCHESTRA_LADDER_ENFORCE"] = enforce
    proc = subprocess.run([sys.executable, str(LADDER), "hook-pre"], input=json.dumps(BARE_LAUNCH), text=True,
                          capture_output=True, cwd=str(tmp_path), env=env, timeout=60)
    return proc.stdout


def test_enforce_is_on_by_default(tmp_path):
    # 0.10.62 (task 893): an unset key means the check is on
    out = json.loads(_run_pre(tmp_path, None))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_enforce_on_denies_launch_without_ladder_line(tmp_path):
    out = json.loads(_run_pre(tmp_path, "1"))
    decision = out["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "ladder.enforce" in decision["permissionDecisionReason"]
    assert "/home/" not in decision["permissionDecisionReason"]
