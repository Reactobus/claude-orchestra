"""hooks/impl/orphan_stop.py (0.10.50): the Stop of the orchestrator waits for an abandoned working copy.

A copy with work (edits or commits outside the base) idle for `orphans.stop_idle_min` blocks the turn unless the board
has a line about its task with a live agent id or with "ждёт пользователя: <what>". Synthetic git repos only.
"""
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

import orphan_stop  # noqa: E402

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
IDLE_MIN = 360


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *GIT_ID, *args], check=True, capture_output=True)


def _setup(tmp_path: Path, copy_name: str = "claude-orchestra-685", branch: str = "feat/685-orphan-stop"):
    """Main copy with origin/main, plus one working copy on a new branch (returned with its path)."""
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "commit", "-q", "--allow-empty", "-m", "init")
    _git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    wt = tmp_path / copy_name
    _git(main, "worktree", "add", "-q", "-b", branch, str(wt))
    return main, wt


def _dirty_and_age(wt: Path, hours: float) -> datetime:
    """Make a dirty file, set its mtime `hours` into the past; the returned time is 'now' for the check."""
    f = wt / "work.txt"
    f.write_text("edit\n", encoding="utf-8")
    mtime = (datetime.now() - timedelta(hours=hours)).timestamp()
    os.utime(f, (mtime, mtime))
    return datetime.now()


def _blocked(main: Path, now: datetime, board: str = "", live: set[str] | None = None, ignore=None) -> list[str]:
    return orphan_stop.abandoned(main, now, IDLE_MIN, list(ignore or []), board, set(live or ()))


def test_idle_copy_without_board_line_blocks(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    items = _blocked(main, now)
    assert len(items) == 1
    assert "claude-orchestra-685" in items[0]
    assert "edits not committed" in items[0]


def test_board_line_with_live_agent_does_not_block(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "| 685 | hooks | agent a1b2c3d4e5f60718 | running |"
    assert _blocked(main, now, board=board, live={"a1b2c3d4e5f60718"}) == []


def test_board_prefix_of_live_agent_does_not_block(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "| 685 | hooks | agent a02ea3c0 | running |"
    assert _blocked(main, now, board=board, live={"a02ea3c0f1d2e3b4"}) == []


def test_board_prefix_of_finished_agent_blocks(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "| 685 | hooks | agent a02ea3c0 | done |"
    assert len(_blocked(main, now, board=board, live={"b7c8d9e0f1a2b3c4"})) == 1


def test_board_token_shorter_than_eight_blocks(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "| 685 | hooks | agent a02ea3c | running |"
    assert len(_blocked(main, now, board=board, live={"a02ea3c0f1d2e3b4"})) == 1


def test_board_line_with_finished_agent_still_blocks(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "| 685 | hooks | agent a1b2c3d4e5f60718 | running |"
    assert len(_blocked(main, now, board=board, live=set())) == 1


def test_owner_wait_line_with_reason_does_not_block(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "685 hooks: ждёт пользователя: решение по порогу"
    assert _blocked(main, now, board=board) == []


def test_owner_wait_line_without_reason_blocks(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    board = "685 hooks: ждёт пользователя:"
    assert len(_blocked(main, now, board=board)) == 1


def test_young_copy_does_not_block(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=2)
    assert _blocked(main, now) == []


def test_ignored_branch_does_not_block(tmp_path):
    main, wt = _setup(tmp_path)
    now = _dirty_and_age(wt, hours=7)
    assert _blocked(main, now, ignore=["feat/685-*"]) == []


def test_commits_outside_base_block(tmp_path):
    main, wt = _setup(tmp_path)
    (wt / "x.txt").write_text("x\n", encoding="utf-8")
    _git(wt, "add", "x.txt")
    _git(wt, "commit", "-q", "-m", "work")
    now = datetime.fromtimestamp(float(subprocess.run(
        ["git", "-C", str(wt), "log", "-1", "--format=%ct"], capture_output=True, text=True, check=True).stdout)
    ) + timedelta(hours=7)
    items = _blocked(main, now)
    assert len(items) == 1
    assert "commits outside" in items[0]


def test_clean_copy_does_not_block(tmp_path):
    main, wt = _setup(tmp_path)
    assert _blocked(main, datetime.now() + timedelta(hours=10)) == []


def test_task_number_from_copy_name_and_branch():
    assert orphan_stop.task_numbers("claude-orchestra-685", "feat/685-orphan-stop") == {"685"}
    assert orphan_stop.task_numbers("wt-x", "feat/42-thing") == {"42"}
    assert orphan_stop.task_numbers("wt", "main") == set()


def test_board_match_uses_number_not_substring():
    lines = orphan_stop.board_lines_for("wt", "b", {"685"}, "task 1685 other\n685 mine")
    assert lines == ["685 mine"]


def test_stop_block_is_fail_open_without_transcript(monkeypatch):
    """A broken payload is silence: no exception reaches the hook runner."""
    import io
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"not json")))
    orphan_stop.main()


def _bg_agent(tmp_path, monkeypatch, attempt, notified):
    """A ladder attempt whose agent ended its turn (meta finished) with a background command (0.10.56)."""
    import json
    import ladder as _ladder
    sub = tmp_path / "projects" / "proj" / "sess" / "subagents"
    sub.mkdir(parents=True)
    rows = [
        {"type": "user", "timestamp": "2026-12-21T10:00:00.000Z", "message": {"role": "user", "content": "task"}},
        {"type": "user", "timestamp": "2026-12-21T10:00:02.000Z",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                                  "content": f"Command running in background with ID: bg{attempt}x."}]}},
    ]
    if notified:
        rows.append({"type": "user", "timestamp": "2026-12-21T10:05:00.000Z",
                     "message": {"role": "user", "content": f"<task-notification><task-id>bg{attempt}x</task-id></task-notification>"}})
    (sub / f"agent-{attempt}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (sub / f"agent-{attempt}.meta.json").write_text(json.dumps({"finished": True}), encoding="utf-8")
    monkeypatch.setattr(_ladder, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(_ladder, "_load_all", lambda: [{"attempt": attempt, "outcome": "running"}])


def test_agent_waiting_on_background_is_live(tmp_path, monkeypatch):
    # 0.10.72: live while its journal is younger than the limit - checked one hour after the journal's last line
    import ladder as _ladder
    _bg_agent(tmp_path, monkeypatch, "a1b2c3d4e5f60718", notified=False)
    now = _ladder._epoch("2026-12-21T10:30:00.000Z")
    assert orphan_stop.live_agent_ids(now=now, hours=6.0) == {"a1b2c3d4e5f60718"}


def test_agent_with_notified_background_is_not_live(tmp_path, monkeypatch):
    _bg_agent(tmp_path, monkeypatch, "a1b2c3d4e5f60718", notified=True)
    assert orphan_stop.live_agent_ids() == set()
