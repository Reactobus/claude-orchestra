"""hooks/impl/stale_stop.py (0.10.54): the Stop of the orchestrator waits for stale ladder attempts and unmerged branches.

Ladder part: pure rows. Branch part: synthetic git repos with an origin/main ref and one origin branch, no network.
"""
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

import stale_stop  # noqa: E402

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
HOURS = 6.0
AGENT_LIVE = "a1b2c3d4e5f60718"
AGENT_DONE = "b2c3d4e5f6071829"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _iso(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds").replace("+00:00", "Z")


def _row(attempt: str, hours_ago: float, ended: str | None = None, outcome: str = "running") -> dict:
    return {"attempt": attempt, "task": 762, "started": _iso(hours_ago), "ended": ended, "outcome": outcome}


def _ladder(rows, live=()):
    return stale_stop.ladder_items(rows, NOW.timestamp(), HOURS, set(live))


def test_finished_agent_on_running_attempt_blocks():
    items = _ladder([_row(AGENT_DONE, 0.5, ended=_iso(0.4))], live=())
    assert len(items) == 1
    assert AGENT_DONE in items[0] and "agent has finished" in items[0]


def test_old_attempt_without_live_agent_blocks():
    items = _ladder([_row(AGENT_DONE, 7)], live=())
    assert len(items) == 1
    assert "running for 7.0 h" in items[0]


def test_old_attempt_with_live_agent_passes():
    assert _ladder([_row(AGENT_LIVE, 7)], live={AGENT_LIVE}) == []


def test_young_attempt_without_end_passes():
    assert _ladder([_row(AGENT_LIVE, 1)], live=()) == []


def test_closed_attempt_is_ignored():
    rows = [_row(AGENT_DONE, 30, ended=_iso(29), outcome="accepted")]
    assert _ladder(rows, live=()) == []


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *GIT_ID, *args], check=True, capture_output=True,
                          text=True).stdout


def _origin_repo(tmp_path: Path, branch: str) -> Path:
    """Main copy with origin/main at its only commit and one origin branch with a commit outside main."""
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "commit", "-q", "--allow-empty", "-m", "init")
    _git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(main, "checkout", "-q", "-b", branch)
    _git(main, "commit", "-q", "--allow-empty", "-m", "work")
    _git(main, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
    _git(main, "checkout", "-q", "main")
    return main


def _branch_items(main: Path, board: str = "", live=(), ignore=()):
    return stale_stop.branch_items(main, datetime.now(), board, list(ignore), set(live))


def test_unmerged_origin_branch_without_cover_blocks(tmp_path):
    main = _origin_repo(tmp_path, "feat/762-probe")
    items = _branch_items(main)
    assert len(items) == 1
    assert "origin/feat/762-probe" in items[0]


def test_unmerged_origin_branch_in_ignore_passes(tmp_path):
    main = _origin_repo(tmp_path, "feat/762-probe")
    assert _branch_items(main, ignore=["feat/762-probe"]) == []


def test_unmerged_origin_branch_on_board_with_live_agent_passes(tmp_path):
    main = _origin_repo(tmp_path, "feat/762-probe")
    board = f"| 762 | feat/762-probe | agent {AGENT_LIVE[:8]} |"
    assert _branch_items(main, board=board, live={AGENT_LIVE}) == []


def test_unmerged_origin_branch_on_board_without_live_agent_blocks(tmp_path):
    main = _origin_repo(tmp_path, "feat/762-probe")
    board = "| 762 | feat/762-probe | waits for owner: ok |"
    assert len(_branch_items(main, board=board, live={AGENT_LIVE})) == 1


def test_merged_origin_branch_passes(tmp_path):
    main = _origin_repo(tmp_path, "feat/762-probe")
    _git(main, "update-ref", "refs/remotes/origin/main", "refs/remotes/origin/feat/762-probe")
    assert _branch_items(main) == []


def test_reason_names_the_three_ways_out():
    text = stale_stop.reason_text(["x"], "output/orchestrator", 'bash "run.sh" ladder.py close')
    assert "ladder.py close" in text and "orphans-ignore.txt" in text and "archive/branches" in text
