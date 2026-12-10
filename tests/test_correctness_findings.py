# LOCAL-OK: light plugin tests, vm.sh does not sync claude-orchestra
"""Regression tests for the correctness audit findings: class_start values, the journal lock, the
SubagentStop evidence hook, per-agent Stop marks, the prompt topic of the cold reader, dead config keys and
the matchers of the edit hooks."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMPL = ROOT / "hooks" / "impl"
sys.path.insert(0, str(IMPL))


def proj_env(proj: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "CLAUDE_PROJECT_DIR": str(proj),
        "LADDER_ROOT": str(proj),
        "LADDER_DIR": str(proj / "ladder"),
        "LADDER_STATE": str(proj / "state"),
        "LADDER_LIVE": str(proj / "state" / "ladder"),
        "LADDER_BOARD": str(proj / "board.md"),
        "LADDER_PROJECTS": str(proj / "projects"),
        "LADDER_ORCH_DIR": str(proj / "projects" / "orch"),
        "CLAUDE_PLUGIN_DATA": str(proj / "plugin-data"),
    })
    env.pop("TMPDIR", None)
    return env


def run_hook(script: str, args: list, payload, proj: Path):
    return subprocess.run([sys.executable, str(IMPL / script), *args], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, timeout=60, env=proj_env(proj), cwd=str(proj))


# ---- class_start values (Н-6) -------------------------------------------------------------------------------------

def _bad_config_write(proj: Path, value):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    cfg = {"ladder": {"enforce": False, "class_start": {"support-quality": value}}}
    return {"tool_name": "Write", "tool_input": {"file_path": str(proj / ".claude" / "orchestra.json"),
                                                  "content": json.dumps(cfg)},
            "hook_event_name": "PreToolUse", "session_id": "s1"}


@pytest.mark.parametrize("value", ["one", None, 2.5])
def test_non_integer_class_start_write_is_refused_with_text(tmp_path, value):
    import class_start_guard
    data = _bad_config_write(tmp_path, value)
    out = class_start_guard.decide(data)
    assert out is not None, "a non-integer class start must not pass silently"
    text = json.dumps(out)
    assert "class_start" in text and "support-quality" in text


def test_non_integer_class_start_is_a_config_error(tmp_path):
    import config
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "orchestra.json").write_text(
        json.dumps({"ladder": {"class_start": {"support-quality": "one"}}}), encoding="utf-8")
    _, errors, _ = config.inspect(tmp_path)
    assert any("class_start" in e for e in errors), errors


def test_ladder_hook_does_not_crash_on_import_with_bad_class_start(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "orchestra.json").write_text(
        json.dumps({"ladder": {"class_start": {"support-quality": "one"}}}), encoding="utf-8")
    r = run_hook("ladder.py", ["hook-pre"], {"hook_event_name": "PreToolUse", "tool_name": "Agent",
                                             "tool_input": {}}, tmp_path)
    assert "Traceback" not in r.stderr.decode("utf-8", "replace"), r.stderr[-800:]
    assert r.returncode == 0


# ---- journal lock (Н-10) ------------------------------------------------------------------------------------------

_RACE_DRIVER = r'''
import argparse, sys, threading, json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import ladder
live = ladder.LIVE_DIR
path = live / "attempts.jsonl"
bad = []
for rnd in range(int(sys.argv[2])):
    if path.exists():
        path.unlink()
    ladder.write_jsonl(path, [ladder.new_record(f"r{rnd}a{i}", "T", "support-quality", 1, "haiku", "low")
                              for i in range(4)])
    parser = ladder.build_parser()
    def close(i):
        args = parser.parse_args(["close", f"r{rnd}a{i}", "--outcome", "accepted",
                                  "--economy", "one short sentence about the economy of the attempt",
                                  "--rounds", "1", "--tests", "1/0",
                                  "--check", "race check => journal row written"])
        ladder.cmd_close(args)
    def append(i):
        ladder.append_record(path, {"attempt": f"r{rnd}n{i}", "outcome": "running", "class": "x", "step": 1})
    threads = [threading.Thread(target=append, args=(i,)) for i in range(8)]
    threads += [threading.Thread(target=close, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    closed = [r for r in rows if r.get("outcome") == "accepted"]
    if len(rows) != 12 or len(closed) != 4:
        bad.append((rnd, len(rows), len(closed)))
print("BAD " + json.dumps(bad))
'''


def test_parallel_close_and_append_keep_every_journal_row(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    driver = tmp_path / "race_driver.py"
    driver.write_text(_RACE_DRIVER, encoding="utf-8")
    r = subprocess.run([sys.executable, str(driver), str(IMPL), "5"], capture_output=True, timeout=300,
                       env=proj_env(proj), cwd=str(proj))
    out = r.stdout.decode("utf-8", "replace")
    assert "BAD []" in out, (out, r.stderr.decode("utf-8", "replace")[-800:])


# ---- SubagentStop evidence (Н-11) ---------------------------------------------------------------------------------

def test_subagent_stop_runs_the_evidence_check(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    text = "Почему упал сервис: это произошло из-за тайм-аута базы."
    r = run_hook("diagnostic-evidence.py", [], {"hook_event_name": "SubagentStop", "session_id": "s-sub",
                                                "agent_id": "a-1", "last_assistant_message": text}, proj)
    assert r.returncode == 0
    assert '"decision": "block"' in r.stdout.decode("utf-8", "replace"), r.stdout[-400:]


# ---- per-agent Stop marks (А-8 / Н-14) ----------------------------------------------------------------------------

def test_stop_mark_of_an_agent_does_not_silence_the_main_session(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    config.stop_block_mark("code_claim_evidence.py", {"session_id": "s1", "agent_id": "agent-7"})
    main_repeat = {"session_id": "s1", "stop_hook_active": True}
    assert config.stop_loop_skip("code_claim_evidence.py", main_repeat) is False
    agent_repeat = {"session_id": "s1", "agent_id": "agent-7", "stop_hook_active": True}
    assert config.stop_loop_skip("code_claim_evidence.py", agent_repeat) is True


# ---- cold reader prompt topic (А-16) ------------------------------------------------------------------------------

@pytest.mark.parametrize("prompt", [
    "открой документ с логами и найди ошибку",
    "покажи сообщение об ошибке из лога",
    "what does this post request return",
    "почему тест упал, посмотри отчёт CI",
])
def test_plain_words_in_ordinary_prompts_do_not_raise_the_reminder(prompt):
    import cold_reader
    assert cold_reader.handle({"hook_event_name": "UserPromptSubmit", "prompt": prompt}) is None


@pytest.mark.parametrize("prompt", [
    "подготовь страницу для выступления",
    "напиши заметку для коллег о релизе",
    "write a message for the team about the release",
])
def test_writing_request_for_others_still_raises_the_reminder(prompt):
    import cold_reader
    out = cold_reader.handle({"hook_event_name": "UserPromptSubmit", "prompt": prompt})
    assert out and "TEXT FOR OTHERS" in out["hookSpecificOutput"]["additionalContext"]


# ---- dead config keys (А-17) --------------------------------------------------------------------------------------

DEAD_KEYS = ("project.name", "project.worktrees_parent", "paths.guidance_file", "ladder.task_line",
             "queue.slot_check_seconds", "machines.night_hours", "orphans.cpu_dead_minutes")


def test_dead_config_keys_are_gone_from_defaults_and_template():
    import config
    template = (ROOT / "templates" / "orchestra.json.example").read_text(encoding="utf-8")
    for key in DEAD_KEYS:
        assert key not in config.DEFAULTS, key
        leaf = key.split(".")[-1]
        assert f'"{leaf}"' not in template, leaf


# ---- edit hook matchers (А-18) ------------------------------------------------------------------------------------

def _matchers(event: str):
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"][event]
    out = {}
    for e in hooks:
        for h in e.get("hooks", []):
            out[h["command"].rsplit(" ", 1)[-1]] = e.get("matcher", "")
    return out


def test_part_done_nudge_also_watches_powershell():
    assert "PowerShell" in _matchers("PostToolUse")["part_done_nudge.py"]


def test_multiedit_reaches_every_hook_that_handles_it():
    pre = _matchers("PreToolUse")
    post = _matchers("PostToolUse")
    assert "MultiEdit" in pre["hook_placement.py"]
    assert "MultiEdit" in post["post_edit_check.py"]
