"""Tests of the request ledger (0.10.7): hooks/impl/request_ledger.py and scripts/ledger.sh.

Run as subprocesses, the way Claude Code runs the hooks (stdin JSON in, stdout JSON out). The project folder is a
temporary one (CLAUDE_PROJECT_DIR); the state folder comes from conftest.py.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "hooks" / "impl" / "request_ledger.py"
SH = ROOT / "scripts" / "ledger.sh"
SID = "sess-ledger"
sys.path.insert(0, str(ROOT / "scripts"))
import gitbash  # noqa: E402


def orchestrator_transcript(tmp_path):
    path = tmp_path / "session.jsonl"
    lines = [{"type": "user", "message": {"content": "orchestrator, come"}},
             {"type": "assistant", "message": {"content": [
                 {"type": "tool_use", "name": "Skill", "input": {"skill": "orchestra-kit:orchestrator"}}]}}]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return str(path)


def plain_transcript(tmp_path):
    path = tmp_path / "plain.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n", encoding="utf-8")
    return str(path)


@pytest.fixture
def project(tmp_path):
    proj = tmp_path / "project"
    (proj / ".claude").mkdir(parents=True)
    return proj


def run(project, args, payload=None, raw=None, env_extra=None):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
    env.update(env_extra or {})
    data = raw if raw is not None else json.dumps(payload or {})
    proc = subprocess.run([sys.executable, str(LEDGER), *args], input=data.encode("utf-8"),
                          capture_output=True, timeout=60, env=env)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout.decode("utf-8", "replace").strip()


def ledger(project):
    return project / "output" / "orchestrator" / "requests.jsonl"


def rows(project):
    path = ledger(project)
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def prompt(project, text, transcript):
    return run(project, ["prompt"], {"hook_event_name": "UserPromptSubmit", "session_id": SID,
                                     "prompt": text, "transcript_path": transcript})


def test_request_is_recorded_as_open(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Запусти поддержки для модели и проверь остров", t)
    prompt(project, "Which model did you launch?", t)
    got = rows(project)
    assert len(got) == 2
    assert all(r["status"] == "open" and r["session_id"] == SID and r["ts"] > 0 for r in got)
    assert got[0]["text"].startswith("Запусти")
    assert len(got[0]["text"]) <= 4000


def test_noise_and_short_replies_are_not_recorded(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "ок", t)
    prompt(project, "да", t)
    prompt(project, "спасибо", t)
    prompt(project, "<task-notification><task-id>a</task-id></task-notification> Agent completed", t)
    prompt(project, "<system-reminder>check the ledger?</system-reminder>", t)
    prompt(project, "> Я запущу агента, когда освободится?\n> Да, сделаю", t)
    assert rows(project) == []


def test_agent_message_is_not_recorded_with_or_without_wrapper(project, tmp_path):
    # 0.10.73 (980): a message of our own background agent is not the owner's request, even when it has a verb.
    t = orchestrator_transcript(tmp_path)
    body = '<agent-message from="agent-980">Task 980 merged, check the branch and run the tests</agent-message>'
    prompt(project, body, t)
    prompt(project, "Another Claude session sent a message:\n" + body, t)
    assert rows(project) == []


def test_owner_request_with_agent_message_words_in_middle_is_recorded(project, tmp_path):
    # 0.10.73 (980): only a message that starts with the agent tag is noise; the owner's words stay a request.
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Check that the agent-message arrived and run the tests", t)
    prompt(project, "Please check the text '<agent-message from=\"x\">' in the log", t)
    got = rows(project)
    assert len(got) == 2
    assert got[0]["text"].startswith("Check that")


def test_long_text_is_cut_and_flattened(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "сделай это\nи ещё " + "x" * 5000, t)  # cyrillic-ok: test data
    got = rows(project)
    assert len(got) == 1
    assert "\n" not in got[0]["text"] and len(got[0]["text"]) == 4000


def test_close_and_list(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Проверь модель на острова", t)
    rid = rows(project)[0]["id"]
    assert "no open" not in run(project, ["list"])
    assert run(project, ["close", rid, "--task", "77", "--agent", "fix-agent"]).startswith("closed")
    state = [r for r in rows(project) if r["id"] == rid][-1]
    assert state["status"] == "closed" and state["resolution"] == "task 77" and state["agent"] == "fix-agent"
    assert run(project, ["list"]) == "no open requests"


def test_close_declined_needs_reason(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Сделай красиво?", t)
    rid = rows(project)[0]["id"]
    bad = subprocess.run([sys.executable, str(LEDGER), "close", rid, "--declined"], capture_output=True,
                         env=dict(os.environ, CLAUDE_PROJECT_DIR=str(project)), timeout=60)
    assert bad.returncode == 2
    assert run(project, ["close", rid, "--declined", "no such model in the library"]).startswith("closed")
    assert rows(project)[-1]["resolution"] == "declined: no such model in the library"


def test_stop_blocks_on_old_open_row(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    old = time.time() - 3600
    ledger(project).parent.mkdir(parents=True)
    ledger(project).write_text(json.dumps({"id": "abc123", "ts": old, "session_id": SID, "text": "Запусти опус",
                                           "status": "open"}) + "\n", encoding="utf-8")
    out = run(project, ["stop"], {"hook_event_name": "Stop", "session_id": SID, "transcript_path": t,
                                  "stop_hook_active": False})
    res = json.loads(out)
    assert res["decision"] == "block"
    assert "abc123" in res["reason"] and "ledger.sh" in res["reason"]
    assert "close" in res["reason"]


def test_stop_is_silent_when_closed_fresh_or_looping(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    old = time.time() - 3600
    ledger(project).parent.mkdir(parents=True)
    ledger(project).write_text(
        json.dumps({"id": "old1", "ts": old, "session_id": SID, "text": "x?", "status": "open"}) + "\n"
        + json.dumps({"id": "old1", "ts": time.time(), "status": "closed", "resolution": "answered"}) + "\n"
        + json.dumps({"id": "new1", "ts": time.time(), "session_id": SID, "text": "y?", "status": "open"}) + "\n",
        encoding="utf-8")
    base = {"hook_event_name": "Stop", "session_id": SID, "transcript_path": t}
    assert run(project, ["stop"], dict(base, stop_hook_active=False)) == ""
    ledger(project).write_text(json.dumps({"id": "old2", "ts": old, "session_id": SID, "text": "z?",
                                           "status": "open"}) + "\n", encoding="utf-8")
    # no own block in this turn yet: the ledger checks the repeat Stop and blocks
    assert run(project, ["stop"], dict(base, stop_hook_active=True)).startswith('{"decision": "block"')


def test_not_orchestrator_session_is_silent(project, tmp_path):
    plain = plain_transcript(tmp_path)
    prompt(project, "Сделай что-нибудь?", plain)
    assert rows(project) == []
    ledger(project).parent.mkdir(parents=True)
    ledger(project).write_text(json.dumps({"id": "o1", "ts": time.time() - 3600, "session_id": SID, "text": "q?",
                                           "status": "open"}) + "\n", encoding="utf-8")
    assert run(project, ["stop"], {"session_id": SID, "transcript_path": plain, "stop_hook_active": False}) == ""
    assert run(project, ["start"], {"source": "compact", "session_id": SID, "transcript_path": plain}) == ""


def test_start_lists_open_rows_after_compact(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    ledger(project).parent.mkdir(parents=True)
    ledger(project).write_text(json.dumps({"id": "open7", "ts": time.time(), "session_id": SID, "text": "Проверь?",
                                           "status": "open"}) + "\n", encoding="utf-8")
    raw = run(project, ["start"], {"source": "compact", "session_id": SID, "transcript_path": t})
    # diagnostics for CI: an empty answer means the orchestrator check or the row read failed
    assert raw, ("empty start", os.path.isfile(t), ledger(project).is_file(), ledger(project).read_text("utf-8"))
    out = json.loads(raw)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "open7" in text
    assert run(project, ["start"], {"source": "resume", "session_id": SID, "transcript_path": t}) == ""


def test_config_switch_off_is_silent(project, tmp_path):
    (project / ".claude" / "orchestra.json").write_text(json.dumps({"ledger": {"enabled": False}}), encoding="utf-8")
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Проверь всё?", t)
    assert rows(project) == []


def test_fail_open_on_broken_input_and_file(project, tmp_path):
    assert run(project, ["stop"], raw="{broken") == ""
    assert run(project, ["prompt"], raw="") == ""
    t = orchestrator_transcript(tmp_path)
    ledger(project).parent.mkdir(parents=True)
    ledger(project).write_text("not json\n[1,2]\n", encoding="utf-8")
    assert run(project, ["stop"], {"session_id": SID, "transcript_path": t, "stop_hook_active": False}) == ""
    assert run(project, ["start"], {"source": "compact", "transcript_path": "/no/such/file"}) == ""


def test_ledger_sh_wrapper_lists(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Сверь номера?", t)
    bash = gitbash.find_bash()  # on Windows a bare "bash" can be the WSL launcher; scripts need Git Bash
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
    if os.name == "nt":  # the script calls "bash" itself: put Git Bash first on PATH
        env["PATH"] = os.path.dirname(bash) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run([bash, str(SH), "list"], capture_output=True, timeout=60, env=env)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    assert "Сверь" in proc.stdout.decode("utf-8", "replace")  # cyrillic-ok: test data


# 0.10.71: a compound message of the owner (journal row 5fdc976bee), paraphrased with the same work verbs
PART_Q = "как сегодня дела на сервере?"  # cyrillic-ok: test data, a part of the message
PART_CMP = "Сравни процесс на локальной машине и на сервере"  # cyrillic-ok: test data, a part of the message
PART_WORK = "подключи плагин, обнови сцены, расставь поддержки"  # cyrillic-ok: test data, a part of the message
PART_CMP2 = "сравни по параметрам, по длительности и по ошибкам"  # cyrillic-ok: test data, a part of the message
PART_OLD = "до сих пор ошибка что больше 7 ГБ хочет"  # cyrillic-ok: test data, a part of the message
COMPOUND = PART_Q + " " + PART_CMP + ", " + PART_WORK + "; " + PART_CMP2 + "; " + PART_OLD
SPLIT_ALL = [PART_Q, PART_CMP, PART_WORK, PART_CMP2, PART_OLD]
TAIL = PART_OLD


def refuse(project, args):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
    return subprocess.run([sys.executable, str(LEDGER), *args], capture_output=True, timeout=60, env=env)


def row_state(project, rid):
    return [r for r in rows(project) if r["id"] == rid][-1]


def test_answered_refused_on_compound_message(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    bad = refuse(project, ["close", rid, "--answered"])
    assert bad.returncode == 2 and b"refused" in bad.stderr
    assert row_state(project, rid)["status"] == "open"
    assert TAIL in run(project, ["list"])  # shown whole, not cut


def test_split_all_five_things_closed_one_by_one(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    out = run(project, ["split", rid, *SPLIT_ALL])
    assert out == "split %s into 5 parts" % rid  # nothing left out: no "not covered" line
    listed = run(project, ["list"])
    assert all(f"{rid}#{k} [open]" in listed for k in (1, 2, 3, 4, 5))
    assert run(project, ["close", rid, "--part", PART_OLD, "--answered", "--part", PART_Q, "--answered"]).count(
        "closed") == 2
    assert row_state(project, f"{rid}#1")["resolution"] == "answered"
    assert f"{rid}#3 [open]" in run(project, ["list"])
    closed = run(project, ["close", rid, "--part", PART_WORK, "--task", "940", "--agent", "fix-agent",
                           "--part", PART_CMP, "--task", "940", "--part", PART_CMP2, "--task", "940"])
    assert closed.count("closed") == 3 and f"closed {rid}#3: task 940" in closed
    assert run(project, ["list"]) == "no open requests"


def test_split_refused_when_work_is_left_out(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    bad = refuse(project, ["split", rid, PART_Q, PART_WORK, PART_OLD])  # PART_CMP and PART_CMP2 left out
    assert bad.returncode == 2 and b"is not named" in bad.stderr
    assert not any(r["id"] == f"{rid}#split" for r in rows(project))


def test_split_warns_on_uncovered_question(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, PART_Q + " " + PART_OLD, t)
    rid = rows(project)[0]["id"]
    # the rest is only the question mark: no work verb, but a "?" - split passes and prints it as not covered
    res = refuse(project, ["split", rid, PART_OLD, PART_Q[:-1]])
    assert res.returncode == 0 and b"not covered" in res.stdout
    assert any(r["id"] == f"{rid}#split" for r in rows(project))


def test_full_split_prints_no_remainder(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    res = refuse(project, ["split", rid, *SPLIT_ALL])
    assert res.returncode == 0 and res.stdout.strip() == ("split %s into 5 parts" % rid).encode()
    assert res.stderr == b""


def test_split_refuses_text_that_is_not_in_message(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    bad = refuse(project, ["split", rid, PART_OLD, "нет такого куска в сообщении"])  # cyrillic-ok: test data
    assert bad.returncode == 2 and b"verbatim" in bad.stderr
    assert not any(r["id"] == f"{rid}#split" for r in rows(project))
    assert refuse(project, ["split", rid, PART_OLD]).returncode == 2  # one thing is not a split


def test_part_with_work_verb_is_refused_alone(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    run(project, ["split", rid, *SPLIT_ALL])
    assert refuse(project, ["close", rid, "--part", PART_WORK, "--answered"]).returncode == 2
    assert run(project, ["close", rid, "--part", PART_Q, "--answered"]).startswith(f"closed {rid}#1")
    assert refuse(project, ["close", rid, "--answered"]).returncode == 2  # a split request needs --part


def test_task_must_be_in_open_registry_when_configured(project, tmp_path):
    (project / ".claude" / "orchestra.json").write_text(
        json.dumps({"paths": {"open_items": "output/orchestrator/open.md"}}), encoding="utf-8")
    (project / "output" / "orchestrator").mkdir(parents=True)
    (project / "output" / "orchestrator" / "open.md").write_text(
        "| N | часть |\n|---|---|\n| 77 | ч1 |\n", encoding="utf-8")  # cyrillic-ok: test data, registry header
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Проверь модель на острова", t)  # cyrillic-ok: test data
    rid = rows(project)[0]["id"]
    assert refuse(project, ["close", rid, "--task", "78"]).returncode == 2
    assert row_state(project, rid)["status"] == "open"
    assert run(project, ["close", rid, "--task", "77"]).startswith("closed")


def test_one_thing_answered_closes_as_before(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Which model did you launch?", t)
    rid = rows(project)[0]["id"]
    assert run(project, ["close", rid, "--answered"]) == f"closed {rid}: answered"
    assert row_state(project, rid)["resolution"] == "answered"


def test_task_on_compound_request_is_refused_without_split(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    bad = refuse(project, ["close", rid, "--task", "922"])
    assert bad.returncode == 2 and b"--one-thing" in bad.stderr and b"split" in bad.stderr
    assert row_state(project, rid)["status"] == "open"


def test_task_with_one_thing_is_closed_and_marked(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, COMPOUND, t)
    rid = rows(project)[0]["id"]
    assert run(project, ["close", rid, "--task", "922", "--one-thing"]).startswith("closed")
    state = row_state(project, rid)
    assert state["status"] == "closed" and state["resolution"] == "task 922" and state["one_thing"] is True


def test_short_request_with_one_verb_closes_as_before(project, tmp_path):
    t = orchestrator_transcript(tmp_path)
    prompt(project, "Проверь модель на острова", t)  # cyrillic-ok: test data, one work verb, short
    rid = rows(project)[0]["id"]
    assert run(project, ["close", rid, "--task", "77"]).startswith("closed")
    assert "one_thing" not in row_state(project, rid)
