# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""guard.py + archive_evidence.py: `git branch -D` of an unmerged branch needs no yes when the archive holds its bundle
at the branch's current tip (0.10.48).

The bundle is `<guard.archive_dir>/<branch with / as __>.bundle`. It passes `git bundle verify` and its tip for
refs/heads/<branch> equals the branch's tip now. A branch that moved on after the bundle, a missing bundle, or an
unmerged branch with no bundle keep the owner's yes.
"""
import json
import subprocess
import sys
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import archive_evidence  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402

GIT_ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def _git(cwd, *args):
    return subprocess.run(["git", *GIT_ID, "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def _cfg(proj):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({}), encoding="utf-8")
    return config.load(proj)


def _unmerged_repo(tmp_path):
    """main has a.txt; branch feat/x adds b.txt; origin/main stays at main (the branch is not merged)."""
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feat/x")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "feature")
    _git(repo, "checkout", "-q", "main")
    return repo


def _bundle(repo, cfg, branch="feat/x"):
    folder = archive_evidence.archive_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / archive_evidence.bundle_name(branch)
    _git(repo, "bundle", "create", str(target), branch)
    return target


def test_bundle_at_branch_tip_allows_branch_delete(tmp_path):
    repo = _unmerged_repo(tmp_path)
    cfg = _cfg(tmp_path / "proj")
    _bundle(repo, cfg)
    assert archive_evidence.branch_bundled(cfg, str(repo), "feat/x") is True
    assert guard.check("git branch -D feat/x", cfg, str(repo), None)[0] is True


def test_branch_moved_on_after_bundle_needs_yes(tmp_path):
    repo = _unmerged_repo(tmp_path)
    cfg = _cfg(tmp_path / "proj")
    _bundle(repo, cfg)
    _git(repo, "checkout", "-q", "feat/x")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "c.txt")
    _git(repo, "commit", "-q", "-m", "after the bundle")
    _git(repo, "checkout", "-q", "main")
    assert archive_evidence.branch_bundled(cfg, str(repo), "feat/x") is False
    assert guard.check("git branch -D feat/x", cfg, str(repo), None)[0] is False


def test_no_bundle_and_unmerged_branch_needs_yes(tmp_path):
    repo = _unmerged_repo(tmp_path)
    cfg = _cfg(tmp_path / "proj")
    assert guard.check("git branch -D feat/x", cfg, str(repo), None)[0] is False


def test_bundle_of_another_branch_under_this_name_is_not_used(tmp_path):
    """A bundle file named for feat/x that holds another branch's refs does not count."""
    repo = _unmerged_repo(tmp_path)
    _git(repo, "branch", "other", "feat/x")
    cfg = _cfg(tmp_path / "proj")
    folder = archive_evidence.archive_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    _git(repo, "bundle", "create", str(folder / "feat__x.bundle"), "other")
    assert archive_evidence.branch_bundled(cfg, str(repo), "feat/x") is False
