# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""guard.py: a branch squash-merged into origin/main is deleted without a yes (0.10.36).

A squash merge puts the branch's changes into origin/main as one new commit, so the branch is not an ancestor of
origin/main and its commits are not the same patches. The branch counts as merged when, for every file it changed
against the merge-base, the file in origin/main equals the file at the branch's end (a deleted file must be absent).
Any git error, or a file that differs, keeps the owner's yes needed.
"""
import json
import subprocess
import sys
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import config  # noqa: E402
import guard  # noqa: E402


def _cfg(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({"guard": {}}), encoding="utf-8")
    return config.load(proj)


def _repo(tmp_path):
    """main has a.txt and c.txt. Branch `sq` edits a.txt, adds b.txt and deletes c.txt. origin/main gets one squash
    commit with the same final content (the squash commit is not an ancestor of the branch)."""
    repo = tmp_path / "work"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.t", *args],
                              capture_output=True, text=True, check=True).stdout

    git("init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    git("add", "a.txt", "c.txt")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "sq")
    (repo / "a.txt").write_text("2\n", encoding="utf-8")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    git("rm", "-q", "c.txt")
    git("add", "a.txt", "b.txt")
    git("commit", "-q", "-m", "work 1")
    git("checkout", "-q", "main")
    # the squash: the same final content, one commit on main, and origin/main points at it
    git("merge", "-q", "--squash", "sq")
    git("commit", "-q", "-m", "squash sq")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "sq")
    return repo


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.t", *args],
                          capture_output=True, text=True, check=True).stdout


def test_squash_merged_branch_is_merged(tmp_path):
    repo = _repo(tmp_path)
    assert guard._merged_into_origin("sq", str(repo)) is True


def test_squash_merged_branch_is_deleted_without_yes(tmp_path):
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D sq", cfg, str(repo), None)[0] is True


def test_branch_with_one_file_differing_in_origin_main_is_not_merged(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("3\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "later change on main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._merged_into_origin("sq", str(repo)) is False
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D sq", cfg, str(repo), None)[0] is False


def test_branch_deleting_a_file_that_main_still_has_is_not_merged(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "c.txt")
    _git(repo, "commit", "-q", "-m", "c back on main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._merged_into_origin("sq", str(repo)) is False


def test_branch_deleting_a_file_that_main_does_not_have_is_merged(tmp_path):
    repo = _repo(tmp_path)
    assert guard._merged_into_origin("sq", str(repo)) is True


def test_branch_without_file_changes_is_merged(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "empty", "main")
    assert guard._merged_into_origin("empty", str(repo)) is True


def test_missing_origin_main_is_not_merged(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert guard._merged_into_origin("sq", str(repo)) is False
