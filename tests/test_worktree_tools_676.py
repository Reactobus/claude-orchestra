"""Task 676 (0.10.65): scripts/worktree_remove.sh and the real `.tools` folder of a working copy.

A link (junction or symlink) is removed as a link. A real folder is removed only when every file of it is matched by
sha256 in the main copy's `.tools` (any path) or is archived first. A link inside the folder, a file over
ARCHIVE_TOOLS_MAX_MB (default 500), or any error - refusal (exit 3), nothing removed. The main copy is only read.
Review 0.10.65: the main copy itself, a folder that is not its worktree, and a `.tools` shared by both copies are
refused (exit 5 from the copy check, before any step).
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
WINDOWS = os.name == "nt"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("powershell") is None,
                                reason="needs bash and powershell (Windows)")
needs_junction = pytest.mark.skipif(not WINDOWS, reason="junctions are created on Windows")


class Cfg:
    """The settings archive_evidence reads: guard.archive_dir (relative to the project) and the size limit."""

    def __init__(self, project: Path):
        self.project = project

    def get(self, key):
        return {"guard.archive_max_mb": 200}.get(key)

    def path(self, key):
        return self.project / "output" / "archive"


def _git(repo: Path, *args: str):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.t", *args],
                          check=True, capture_output=True, text=True)


def _setup(tmp_path):
    """Main repository with a main `.tools` (ignored by git), a detached working copy with a tracked change, an
    untracked file, and a real `.tools` folder whose one file is the same as the main copy's file."""
    repo = base._repo(tmp_path)
    (repo / ".gitignore").write_text(".tools/\noutput/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore tools and output")
    copy = tmp_path / "copy"
    _git(repo, "worktree", "add", "-q", "--detach", str(copy))
    (copy / "a.txt").write_text("changed\n", encoding="utf-8")
    (copy / "notes.md").write_text("untracked notes\n", encoding="utf-8")
    (repo / ".tools" / "sub").mkdir(parents=True)
    (repo / ".tools" / "tool.exe").write_bytes(b"EXE-A")
    (repo / ".tools" / "sub" / "lib.dll").write_bytes(b"DLL-B")
    (copy / ".tools" / "old").mkdir(parents=True)
    (copy / ".tools" / "old" / "tool.exe.old-1").write_bytes(b"EXE-A")  # same bytes, other path
    _age(copy)
    return repo, copy


def _age(copy: Path):
    old = time.time() - 3 * 3600
    for root, dirs, files in os.walk(copy):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in files:
            os.utime(os.path.join(root, name), (old, old))


def _run(repo: Path, copy, extra_env: dict | None = None):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(repo), LQ_PYTHON=sys.executable, **(extra_env or {}))
    return subprocess.run(["bash", str(REPO_SH), str(copy)], env=env, capture_output=True, text=True, timeout=120)


def _main_intact(repo: Path):
    assert (repo / ".tools" / "tool.exe").read_bytes() == b"EXE-A"
    assert (repo / ".tools" / "sub" / "lib.dll").read_bytes() == b"DLL-B"


def _vaults(repo: Path):
    store = repo / "output" / "archive"
    return list(store.glob("*.tools")) if store.is_dir() else []


@needs_bash
@needs_junction
def test_1_link_tools_is_removed_as_a_link(tmp_path):
    repo, copy = _setup(tmp_path)
    shutil.rmtree(copy / ".tools")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(copy / ".tools"), str(repo / ".tools")], check=True,
                   capture_output=True)
    done = _run(repo, copy)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not copy.exists()
    _main_intact(repo)  # the link goes, the main copy's folder stays


@needs_bash
def test_2_real_folder_with_all_files_matched_is_removed(tmp_path):
    repo, copy = _setup(tmp_path)
    done = _run(repo, copy)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "matched in the main copy" in done.stdout and "tool.exe.old-1" in done.stdout
    assert not copy.exists()
    assert _vaults(repo) == []  # nothing needed the archive
    _main_intact(repo)


@needs_bash
def test_3_missing_file_is_archived_with_manifest(tmp_path):
    repo, copy = _setup(tmp_path)
    (copy / ".tools" / "new").mkdir()
    (copy / ".tools" / "new" / "extra.bin").write_bytes(b"NEW")
    done = _run(repo, copy)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "new/extra.bin" in done.stdout and "archived" in done.stdout
    assert not copy.exists()
    vaults = _vaults(repo)
    assert len(vaults) == 1
    assert (vaults[0] / "new" / "extra.bin").read_bytes() == b"NEW"
    import hashlib
    import json
    manifest = next((repo / "output" / "archive").glob("*.tools.manifest.json"))
    record = json.loads(manifest.read_text(encoding="utf-8"))["archived"][0]
    assert record == {"path": "new/extra.bin", "size": 3, "sha256": hashlib.sha256(b"NEW").hexdigest()}
    _main_intact(repo)


@needs_bash
def test_4_total_over_the_limit_refuses_and_keeps_everything(tmp_path):
    repo, copy = _setup(tmp_path)
    (copy / ".tools" / "big.bin").write_bytes(b"B" * 100)
    done = _run(repo, copy, {"ARCHIVE_TOOLS_MAX_MB": "0.000001"})
    assert done.returncode == 3, done.stdout + done.stderr
    assert "ARCHIVE_TOOLS_MAX_MB" in done.stdout and "big.bin" in done.stdout
    assert copy.exists() and (copy / ".tools" / "big.bin").read_bytes() == b"B" * 100
    assert (copy / ".tools" / "old" / "tool.exe.old-1").is_file()
    assert _vaults(repo) == []
    _main_intact(repo)


@needs_bash
@needs_junction
def test_5_link_inside_tools_refuses_and_main_is_not_reached(tmp_path):
    repo, copy = _setup(tmp_path)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(copy / ".tools" / "linked"), str(repo / ".tools")], check=True,
                   capture_output=True)
    done = _run(repo, copy)
    assert done.returncode == 3, done.stdout + done.stderr
    assert "linked" in done.stdout
    assert copy.exists() and (copy / ".tools" / "old" / "tool.exe.old-1").is_file()
    _main_intact(repo)  # the link was not followed: the main copy's files are still there


def test_6_copy_error_keeps_copy_and_tools(tmp_path):
    repo, copy = _setup(tmp_path)
    (copy / ".tools" / "new").mkdir()
    (copy / ".tools" / "new" / "extra.bin").write_bytes(b"NEW")
    (repo / "output").mkdir()
    (repo / "output" / "archive").write_text("a file where the archive folder must be\n", encoding="utf-8")
    ok, text = archive_evidence.save_tools(Cfg(repo), str(copy), str(repo))
    assert ok is False and "nothing removed" in text
    assert (copy / ".tools" / "new" / "extra.bin").read_bytes() == b"NEW"
    assert (copy / ".tools" / "old" / "tool.exe.old-1").read_bytes() == b"EXE-A"
    _main_intact(repo)


@needs_bash
def test_7_script_on_the_main_copy_itself_is_refused(tmp_path):
    repo, _copy = _setup(tmp_path)
    variants = [str(repo), str(repo).upper(), str(repo).replace("\\", "/"), str(repo).upper().replace("\\", "/")]
    for variant in variants:
        done = _run(repo, variant)
        assert done.returncode == 5, (variant, done.stdout + done.stderr)
        assert "not a working copy" in done.stdout
        _main_intact(repo)
        assert (repo / "a.txt").read_text(encoding="utf-8") == "1\n"  # the main copy's tracked file is intact
    assert repo.exists() and _vaults(repo) == []


@needs_bash
@needs_junction
def test_8_main_tools_junction_to_copy_tools_is_refused(tmp_path):
    repo, copy = _setup(tmp_path)
    shutil.rmtree(repo / ".tools")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(repo / ".tools"), str(copy / ".tools")], check=True,
                   capture_output=True)
    done = _run(repo, copy)
    assert done.returncode in (3, 5), done.stdout + done.stderr
    assert copy.exists() and (copy / ".tools" / "old" / "tool.exe.old-1").read_bytes() == b"EXE-A"
    assert os.path.lexists(repo / ".tools")  # the main copy's .tools link was not removed by the script


@needs_bash
def test_9_folder_that_is_not_a_worktree_is_refused(tmp_path):
    repo = base._repo(tmp_path)
    plain = tmp_path / "plain"
    (plain / ".tools").mkdir(parents=True)
    (plain / ".tools" / "tool.exe").write_bytes(b"EXE-A")
    (plain / "a.txt").write_text("not a worktree\n", encoding="utf-8")
    done = _run(repo, plain)
    assert done.returncode == 5, done.stdout + done.stderr
    assert "not in git worktree list" in done.stdout
    assert (plain / ".tools" / "tool.exe").read_bytes() == b"EXE-A"
    assert (plain / "a.txt").is_file()


def test_10_hard_link_to_main_file_is_not_a_match(tmp_path):
    # 0.10.65 (review): a file of the copy that is the same physical file as the main copy's file is not evidence;
    # it goes to the archive as missing (the copy's name is the same, the bytes are the same)
    repo, copy = _setup(tmp_path)
    (copy / ".tools" / "hard.exe").unlink(missing_ok=True)
    try:
        os.link(repo / ".tools" / "tool.exe", copy / ".tools" / "hard.exe")
    except OSError:
        pytest.skip("hard links are not available here")
    ok, text = archive_evidence.save_tools(Cfg(repo), str(copy), str(repo))
    assert ok is True, text
    assert "archived" in text and "hard.exe" in text
    assert _vaults(repo) and (_vaults(repo)[0] / "hard.exe").read_bytes() == b"EXE-A"
    _main_intact(repo)
