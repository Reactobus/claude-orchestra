# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""Task 676 (0.10.63): a working copy with untracked files is archived before `git worktree remove --force`.

archive_evidence.save_worktree writes the tracked patch, a tar of the untracked files and a manifest (sha256 of every
file). worktree_archived accepts the copy only when the manifest matches the patch and every untracked file byte for
byte. scripts/worktree_remove.sh archives first; a real `.tools` folder is handled by
archive_evidence.save_tools (0.10.65, see test_worktree_tools_676.py).
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import archive_evidence  # noqa: E402
import test_git_owner_yes as base  # noqa: E402

REPO_SH = Path(__file__).resolve().parent.parent / "scripts" / "worktree_remove.sh"


class Cfg:
    """The two settings archive_evidence reads: guard.archive_dir (relative to the project) and the size limit."""

    def __init__(self, project: Path, max_mb: float = 200):
        self.project = project
        self.max_mb = max_mb

    def get(self, key):
        return {"guard.archive_max_mb": self.max_mb}.get(key)

    def path(self, key):
        return self.project / "output" / "archive"


def _copy(tmp_path):
    """A repository and a worktree of it (detached) with one tracked change and one untracked file."""
    repo = base._repo(tmp_path)
    copy = tmp_path / "copy"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(copy)], check=True)
    (copy / "a.txt").write_text("changed\n", encoding="utf-8")  # tracked change
    (copy / "notes.md").write_text("untracked notes\n", encoding="utf-8")  # untracked
    return repo, copy


def _age(copy: Path):
    old = time.time() - 3 * 3600
    for root, dirs, files in os.walk(copy):
        if ".git" in dirs:
            dirs.remove(".git")
        for f in files:
            os.utime(os.path.join(root, f), (old, old))


def test_save_then_check_accepts_the_copy(tmp_path):
    repo, copy = _copy(tmp_path)
    cfg = Cfg(repo)
    assert archive_evidence.worktree_archived(cfg, str(copy)) is False  # nothing saved yet
    ok, text = archive_evidence.save_worktree(cfg, str(copy))
    assert ok, text
    assert archive_evidence.worktree_archived(cfg, str(copy)) is True
    names = sorted(p.name for p in (repo / "output" / "archive").iterdir())
    assert any(n.endswith(".manifest.json") for n in names) and any(n.endswith(".tar") for n in names)


def test_changed_untracked_file_after_save_is_not_saved(tmp_path):
    repo, copy = _copy(tmp_path)
    cfg = Cfg(repo)
    assert archive_evidence.save_worktree(cfg, str(copy))[0]
    (copy / "notes.md").write_text("edited after the save\n", encoding="utf-8")
    assert archive_evidence.worktree_archived(cfg, str(copy)) is False


def test_untracked_file_missing_from_manifest_is_not_saved(tmp_path):
    repo, copy = _copy(tmp_path)
    cfg = Cfg(repo)
    assert archive_evidence.save_worktree(cfg, str(copy))[0]
    (copy / "late.txt").write_text("appeared after the save\n", encoding="utf-8")
    assert archive_evidence.worktree_archived(cfg, str(copy)) is False


def test_changed_tracked_patch_after_save_is_not_saved(tmp_path):
    repo, copy = _copy(tmp_path)
    cfg = Cfg(repo)
    assert archive_evidence.save_worktree(cfg, str(copy))[0]
    (copy / "a.txt").write_text("changed again\n", encoding="utf-8")
    assert archive_evidence.worktree_archived(cfg, str(copy)) is False


def test_manifest_with_wrong_hash_or_missing_tar_is_not_saved(tmp_path):
    repo, copy = _copy(tmp_path)
    cfg = Cfg(repo)
    assert archive_evidence.save_worktree(cfg, str(copy))[0]
    store = repo / "output" / "archive"
    manifest = next(store.glob("*.manifest.json"))
    tar = store / manifest_tar(manifest)
    tar.rename(tar.with_suffix(".moved"))
    assert archive_evidence.worktree_archived(cfg, str(copy)) is False
    tar.with_suffix(".moved").rename(tar)
    text = manifest.read_text(encoding="utf-8").replace('"notes.md": "', '"notes.md": "0')
    manifest.write_text(text, encoding="utf-8")
    assert archive_evidence.worktree_archived(cfg, str(copy)) is False


def manifest_tar(manifest: Path) -> str:
    import json
    return json.loads(manifest.read_text(encoding="utf-8"))["tar"]


def test_no_manifest_is_not_saved(tmp_path):
    repo, copy = _copy(tmp_path)
    assert archive_evidence.worktree_archived(Cfg(repo), str(copy)) is False


def test_secret_like_untracked_name_is_refused(tmp_path):
    repo, copy = _copy(tmp_path)
    (copy / "api_token.txt").write_text("not for the archive\n", encoding="utf-8")
    cfg = Cfg(repo)
    ok, text = archive_evidence.save_worktree(cfg, str(copy))
    assert ok is False and "secret-like" in text
    assert not (repo / "output" / "archive").exists() or not any((repo / "output" / "archive").iterdir())


def test_profile_folder_name_is_refused(tmp_path):
    repo, copy = _copy(tmp_path)
    (copy / "Default").mkdir()
    (copy / "Default" / "data.bin").write_bytes(b"x")
    ok, text = archive_evidence.save_worktree(Cfg(repo), str(copy))
    assert ok is False and "secret-like" in text  # the folder name Default is a browser-profile name


def test_size_limit_refuses_the_save(tmp_path):
    repo, copy = _copy(tmp_path)
    ok, text = archive_evidence.save_worktree(Cfg(repo, max_mb=0.000001), str(copy))
    assert ok is False and "guard.archive_max_mb" in text


def test_clean_copy_needs_nothing(tmp_path):
    repo = base._repo(tmp_path)
    copy = tmp_path / "clean"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(copy)], check=True)
    assert archive_evidence.save_worktree(Cfg(repo), str(copy))[0] is True
    assert not (repo / "output" / "archive").exists()


needs_bash = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("powershell") is None,
                                reason="needs bash and powershell (Windows)")


@needs_bash
def test_script_archives_a_real_tools_folder_missing_in_main(tmp_path):
    # 0.10.65: a real .tools folder with a file the main copy does not have - the file is archived with a manifest
    # and the folder goes; the full set of cases is in test_worktree_tools_676.py
    repo, copy = _copy(tmp_path)
    (copy / ".tools").mkdir()
    (copy / ".tools" / "tool.bin").write_bytes(b"1")
    _age(copy)  # not live: the live check passes
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(repo), LQ_PYTHON=sys.executable)
    done = subprocess.run(["bash", str(REPO_SH), str(copy)], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not copy.exists()
    assert any((repo / "output" / "archive").glob("*.tools/tool.bin"))


@needs_bash
def test_script_refuses_a_live_copy_and_touches_nothing(tmp_path):
    repo, copy = _copy(tmp_path)  # the files were just written: live
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(repo), LQ_PYTHON=sys.executable)
    done = subprocess.run(["bash", str(REPO_SH), str(copy)], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 4, done.stdout + done.stderr
    assert "live" in done.stdout
    assert (copy / "notes.md").is_file() and (copy / "a.txt").read_text(encoding="utf-8") == "changed\n"
    assert not (repo / "output" / "archive").exists()  # nothing archived either: the check runs first


@needs_bash
def test_script_archives_and_removes_a_copy_with_untracked_file(tmp_path):
    repo, copy = _copy(tmp_path)
    _age(copy)
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(repo), LQ_PYTHON=sys.executable)
    done = subprocess.run(["bash", str(REPO_SH), str(copy)], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not copy.exists()
    store = repo / "output" / "archive"
    assert any(store.glob("*.tar")) and any(store.glob("*.patch")) and any(store.glob("*.manifest.json"))


def test_guard_allows_worktree_remove_force_once_the_copy_is_archived(tmp_path):
    import config
    import guard
    repo, copy = _copy(tmp_path)
    _age(copy)
    cmd = f'git worktree remove --force "{copy}"'
    cfg = config.load(repo)
    tr = base._transcript(tmp_path, [base._owner("ok")])
    assert guard.check(cmd, cfg, str(repo), base._pre(cmd, tr))[0] is False  # not archived: needs the owner's yes
    assert archive_evidence.save_worktree(cfg, str(copy))[0]
    assert guard.check(cmd, cfg, str(repo), base._pre(cmd, tr))[0] is True
