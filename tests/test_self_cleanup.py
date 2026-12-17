# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""guard.py + archive_evidence.py: clean-up without a new yes when the work is saved in the archive (0.10.43).

`git stash drop stash@{N}` and `git worktree remove --force <folder>` need no owner's yes when the archive folder
(`guard.archive_dir`, default output/archive) holds a file with the same bytes as the patch git makes for that work.
Without the archive file, or with one byte different, the owner's yes naming the object is still needed. A branch
that is not merged into origin/main is deleted without the yes only when the archive holds its whole change
(`git diff origin/main...<branch> --binary`) as the same bytes. Tests: allowed with the archive, refused without it,
refused on a hash mismatch, refused for an unmerged branch with no archive.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import cmdparse  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402

GIT_ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def _git(cwd, *args):
    done = subprocess.run(["git", *GIT_ID, "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout


def _bytes(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, check=True).stdout


def _cfg(proj):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({}), encoding="utf-8")
    return config.load(proj)


def _archive(proj, name, data):
    folder = proj / "output" / "archive"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _lift(cmd, cwd, cfg):
    return guard.git_lift(cmdparse.expand(cmd), str(cwd), cmd, cfg)


def _stash_repo(tmp_path):
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "stash", "push", "-q", "-m", "wip")
    return repo


def test_stash_drop_allowed_when_archived_same_bytes(tmp_path):
    proj = tmp_path / "proj"
    repo = _stash_repo(tmp_path)
    cfg = _cfg(proj)
    _archive(proj, "stash0.patch", _bytes(repo, "stash", "show", "-p", "--include-untracked", "stash@{0}"))
    assert _lift("git stash drop stash@{0}", repo, cfg) == []


def test_stash_drop_needs_yes_without_archive(tmp_path):
    proj = tmp_path / "proj"
    repo = _stash_repo(tmp_path)
    cfg = _cfg(proj)
    assert _lift("git stash drop stash@{0}", repo, cfg) == ["stash@{0}", str(repo)]


def test_stash_drop_needs_yes_on_hash_mismatch(tmp_path):
    proj = tmp_path / "proj"
    repo = _stash_repo(tmp_path)
    cfg = _cfg(proj)
    patch = _bytes(repo, "stash", "show", "-p", "--include-untracked", "stash@{0}")
    _archive(proj, "stash0.patch", patch + b" ")  # one extra byte: another patch
    assert _lift("git stash drop stash@{0}", repo, cfg) == ["stash@{0}", str(repo)]


def _worktree(tmp_path):
    repo = _repo(tmp_path)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "feat/wt", str(wt))
    (wt / "a.txt").write_text("changed\n", encoding="utf-8")
    old = time.time() - 3 * 3600  # 0.10.53: a copy with work is not live (no file changed for 3 h)
    os.utime(wt / "a.txt", (old, old))
    return repo, wt


def test_worktree_remove_allowed_when_archived_same_bytes(tmp_path):
    proj = tmp_path / "proj"
    repo, wt = _worktree(tmp_path)
    cfg = _cfg(proj)
    _archive(proj, "wt.patch", _bytes(wt, "diff", "HEAD", "--binary", "--no-color"))
    assert _lift(f"git worktree remove --force {wt}", repo, cfg) == []


def test_worktree_remove_needs_yes_without_archive(tmp_path):
    proj = tmp_path / "proj"
    repo, wt = _worktree(tmp_path)
    cfg = _cfg(proj)
    assert _lift(f"git worktree remove --force {wt}", repo, cfg) == [str(wt)]


def test_worktree_remove_needs_yes_on_hash_mismatch(tmp_path):
    proj = tmp_path / "proj"
    repo, wt = _worktree(tmp_path)
    cfg = _cfg(proj)
    _archive(proj, "wt.patch", b"an older patch\n")
    assert _lift(f"git worktree remove --force {wt}", repo, cfg) == [str(wt)]


def test_worktree_with_untracked_file_is_not_archived(tmp_path):
    proj = tmp_path / "proj"
    repo, wt = _worktree(tmp_path)
    (wt / "new.txt").write_text("untracked\n", encoding="utf-8")  # not in the patch: never saved by it
    cfg = _cfg(proj)
    _archive(proj, "wt.patch", _bytes(wt, "diff", "HEAD", "--binary", "--no-color"))
    assert _lift(f"git worktree remove --force {wt}", repo, cfg) == [str(wt)]


def test_worktree_remove_without_force_is_a_finding_since_0_10_53(tmp_path):
    # 0.10.53 (task 676): a plain remove goes through the live-copy check too; a not-live copy needs no yes
    repo, wt = _worktree(tmp_path)
    assert guard.destructive_findings(f"git worktree remove {wt}") == ["git worktree remove"]
    assert guard.destructive_findings(f"git worktree remove --force {wt}") == ["git worktree remove --force"]
    assert _lift(f"git worktree remove {wt}", repo, _cfg(tmp_path / "proj")) == []


def test_unmerged_branch_delete_needs_yes(tmp_path):
    proj = tmp_path / "proj"
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feat/x")
    (repo / "b.txt").write_text("only here\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "x")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "main")  # a local stand-in for origin/main
    cfg = _cfg(proj)
    assert _lift("git branch -D feat/x", repo, cfg) == ["feat/x", str(repo)]


def _unmerged_branch(tmp_path):
    proj = tmp_path / "proj"
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feat/x")
    (repo / "b.txt").write_text("only here\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "x")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "main")
    return proj, repo


def test_branch_delete_allowed_when_archive_has_same_change(tmp_path):
    proj, repo = _unmerged_branch(tmp_path)
    cfg = _cfg(proj)
    _archive(proj, "feat-x.patch", _bytes(repo, "diff", "origin/main...feat/x", "--binary", "--no-color"))
    assert _lift("git branch -D feat/x", repo, cfg) == []


def test_branch_delete_needs_yes_when_archive_differs(tmp_path):
    proj, repo = _unmerged_branch(tmp_path)
    cfg = _cfg(proj)
    _archive(proj, "feat-x.patch", b"a different change\n")
    assert _lift("git branch -D feat/x", repo, cfg) == ["feat/x", str(repo)]
