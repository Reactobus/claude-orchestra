# ruff: noqa: E501  (long lines here are transcript JSON strings)
"""Resumed agent: an attempt whose agent ended its turn is blocked only while the agent is really finished.

The subagent journal is synthetic, written as the agent runtime writes it: assistant lines carry message.stop_reason
("end_turn" when the turn ends), user lines are the orchestrator's message (SendMessage) or a background notice.
Blocks that must stay: finished and not resumed; resumed and finished again without closing the attempt.
A block that must go: finished, resumed, working again. Another agent's message does not touch this agent's journal.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMPL = ROOT / "hooks" / "impl"
sys.path.insert(0, str(IMPL))
import ladder  # noqa: E402
import after_compact  # noqa: E402
import stale_stop  # noqa: E402

AGENT = "a1a1a1a1a1a1a1a1"
OTHER = "b2b2b2b2b2b2b2b2"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc).timestamp()


def _ts(sec):
    return f"2026-12-30T10:{sec // 60:02d}:{sec % 60:02d}.000Z"


def _task(sec):
    return {"type": "user", "timestamp": _ts(sec), "message": {"role": "user", "content": "task"}}


def _end(sec):
    return {"type": "assistant", "timestamp": _ts(sec),
            "message": {"id": f"e{sec}", "stop_reason": "end_turn", "content": [{"type": "text", "text": "report"}]}}


def _msg(sec):
    return {"type": "user", "timestamp": _ts(sec),
            "message": {"role": "user", "content": "The coordinator sent a message while you were working: T1"}}


def _work(sec):
    return {"type": "assistant", "timestamp": _ts(sec),
            "message": {"id": f"w{sec}", "stop_reason": "tool_use",
                        "content": [{"type": "tool_use", "id": f"t{sec}", "name": "Bash"}]}}


def _row(ended=_ts(5)):
    return {"attempt": AGENT, "task": "T1", "outcome": "running", "started": _ts(0), "ended": ended}


def _items(row):
    return stale_stop.ladder_items([row], NOW, 10.0, set())


@pytest.fixture
def journals(tmp_path, monkeypatch):
    sub = tmp_path / "projects" / "proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [])

    def write(agent, rows):
        (sub / f"agent-{agent}.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        # the meta of a resumed agent has no "finished" key (seen in a real journal)
        (sub / f"agent-{agent}.meta.json").write_text(json.dumps({"model": "haiku", "effort": "low", "description": "t"}), encoding="utf-8")

    return write


def test_finished_and_not_resumed_blocks(journals):
    journals(AGENT, [_task(0), _end(5)])
    row = _row()
    assert after_compact.finished_unprocessed(row) is True
    assert len(_items(row)) == 1


def test_resumed_and_working_again_does_not_block(journals):
    journals(AGENT, [_task(0), _end(5), _msg(7), _work(8)])
    row = _row()
    assert after_compact.finished_unprocessed(row) is False
    assert _items(row) == []


def test_resumed_then_finished_again_blocks(journals):
    journals(AGENT, [_task(0), _end(5), _msg(7), _work(8), _end(9)])
    row = _row()
    assert after_compact.finished_unprocessed(row) is True
    assert len(_items(row)) == 1


def test_message_to_another_agent_keeps_block(journals):
    journals(AGENT, [_task(0), _end(5)])
    journals(OTHER, [_task(0), _end(5), _msg(7), _work(8)])
    row = _row()
    assert after_compact.finished_unprocessed(row) is True
    assert len(_items(row)) == 1


def test_collect_clears_ended_while_working_again(journals):
    journals(AGENT, [_task(0), _end(5), _msg(7), _work(8)])
    rec = _row()
    assert ladder.collect_one(rec) is True
    assert rec["ended"] is None


def test_collect_sets_ended_on_second_finish(journals):
    journals(AGENT, [_task(0), _end(5), _msg(7), _work(8), _end(9)])
    rec = _row(ended=None)
    assert ladder.collect_one(rec) is True
    assert rec["ended"] == _ts(9)


LIMIT_H = 6.0  # stale_stop.ladder_hours
LATE = datetime(2026, 12, 30, 17, 0, tzinfo=timezone.utc).timestamp()  # 7 h after the start, 7 h after the last line
BG_NOW = datetime(2026, 12, 30, 13, 8, tzinfo=timezone.utc).timestamp()  # 3 h after the last line of the background case


def _live_row(monkeypatch, row):
    import orphan_stop  # noqa: E402
    monkeypatch.setattr(ladder, "_load_all", lambda: [row])
    return orphan_stop


def test_woken_then_journal_stops_is_named_after_hours(journals, monkeypatch):
    # woken, the journal does not grow after 10:08 (agent gone, session dead); started 10:00
    journals(AGENT, [_task(0), _end(5), _msg(7), _work(8)])
    row = _row()
    orphan_stop = _live_row(monkeypatch, row)
    live = orphan_stop.live_agent_ids(now=LATE, hours=LIMIT_H)
    assert AGENT not in live
    assert len(stale_stop.ladder_items([row], LATE, LIMIT_H, live)) == 1


def test_silent_3h_on_background_wait_is_not_named(journals, monkeypatch):
    # the agent waits on its background command, the journal is silent for 3 h
    journals(AGENT, [_task(0), _work(1), {"type": "user", "timestamp": _ts(2), "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1",
         "content": "Command running in background with ID: bg9a9a"}]}}, _work(8)])
    row = _row(ended=None)
    orphan_stop = _live_row(monkeypatch, row)
    live = orphan_stop.live_agent_ids(now=BG_NOW, hours=LIMIT_H)
    assert AGENT in live
    assert stale_stop.ladder_items([row], BG_NOW, LIMIT_H, live) == []


def test_journal_older_than_limit_is_named(journals, monkeypatch):
    # a running attempt with work lines only, no resume: the last line is 10:05, now 17:00
    journals(AGENT, [_task(0), _work(5)])
    row = _row(ended=None)
    orphan_stop = _live_row(monkeypatch, row)
    live = orphan_stop.live_agent_ids(now=LATE, hours=LIMIT_H)
    assert AGENT not in live
    assert len(stale_stop.ladder_items([row], LATE, LIMIT_H, live)) == 1


def test_no_journal_keeps_old_behaviour(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "none")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [])
    row = _row(ended=None)
    orphan_stop = _live_row(monkeypatch, row)
    live = orphan_stop.live_agent_ids(now=LATE, hours=LIMIT_H)
    assert AGENT in live
    assert stale_stop.ladder_items([row], LATE, LIMIT_H, live) == []


def test_without_journal_keeps_old_test(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "PROJECTS", tmp_path / "none")
    monkeypatch.setattr(ladder, "EXTRA_PROJECTS", [])
    assert after_compact.finished_unprocessed(_row()) is True
    assert after_compact.finished_unprocessed(_row(ended=None)) is False
