# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""scripts/branch_archive.sh (0.10.55): saves a branch as `<guard.archive_dir>/<branch with / as __>.bundle`, verifies
it, and the guard then lets `git branch -D <branch>` through while the branch stays at that tip."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "branch_archive.sh"
IMPL = ROOT / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import archive_evidence  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402

GIT_ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash is needed for the script")


def _git(cwd, *args):
    return subprocess.run(["git", *GIT_ID, "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def _repo(tmp_path, cfg_json):
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "orchestra.json").write_text(json.dumps(cfg_json), encoding="utf-8")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    _git(repo, "add", "a.txt", ".claude/orchestra.json")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feat/x")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "feature")
    _git(repo, "checkout", "-q", "main")
    return repo


def _run(repo, branch):
    return subprocess.run([BASH, SCRIPT.as_posix(), branch], cwd=str(repo), capture_output=True, text=True)


def test_script_saves_verified_bundle_and_guard_lets_delete_through(tmp_path):
    repo = _repo(tmp_path, {"guard": {"archive_dir": "arch"}})
    res = _run(repo, "feat/x")
    assert res.returncode == 0, res.stdout + res.stderr
    bundle = repo / "arch" / "feat__x.bundle"
    assert bundle.is_file()
    cfg = config.load(repo)
    assert archive_evidence.branch_bundled(cfg, str(repo), "feat/x") is True
    assert guard.check("git branch -D feat/x", cfg, str(repo), None)[0] is True


def test_script_default_folder_is_output_archive(tmp_path):
    repo = _repo(tmp_path, {})
    assert _run(repo, "feat/x").returncode == 0
    assert (repo / "output" / "archive" / "feat__x.bundle").is_file()


def test_script_keeps_old_bundle_when_branch_moved_on(tmp_path):
    repo = _repo(tmp_path, {})
    _run(repo, "feat/x")
    _git(repo, "checkout", "-q", "feat/x")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "c.txt")
    _git(repo, "commit", "-q", "-m", "more")
    _git(repo, "checkout", "-q", "main")
    assert _run(repo, "feat/x").returncode == 0
    folder = repo / "output" / "archive"
    assert len(list(folder.glob("feat__x*.bundle*"))) == 2  # the new bundle and the kept old one
    assert archive_evidence.branch_bundled(config.load(repo), str(repo), "feat/x") is True


def test_block_message_names_the_script(tmp_path):
    repo = _repo(tmp_path, {})
    res = guard.check("git branch -D feat/x", config.load(repo), str(repo), None)
    assert res[0] is False
    assert "scripts/branch_archive.sh" in str(res[1])
    assert str(res[1]).count("Clean-up of a branch merged") == 1


def test_script_refuses_missing_branch_and_option_like_name(tmp_path):
    repo = _repo(tmp_path, {})
    assert _run(repo, "no/such").returncode != 0
    assert _run(repo, "-x").returncode != 0
    assert not (repo / "output" / "archive").exists()
