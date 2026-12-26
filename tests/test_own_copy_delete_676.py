# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""0.10.64 (task 676): the agent clears its own linked working copies without a yes.

1. A recursive delete of a folder strictly inside a linked copy (`git worktree list`) is allowed when no file with a
   model extension is at or under it and the copy is not live. The main copy, the copy folder itself, a path outside
   every copy and a copy holding a model file are refused.
2. The page-check browser profile (`page-check-<id>/Default/...` in the copy's output/ or in `--port`) is not a secret:
   it is not archived and goes with the copy; the owner's own secret-like names are still refused.
3. tar, robocopy and xcopy with a model file are refused (their arguments are written names). A copy (cp, Copy-Item)
   of a model file as a source stays allowed: it reads the file (test_guard_entry).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import archive_evidence  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402

GIT_ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
HOUR_AGO = time.time() - 3600


def _git(cwd, *args):
    return subprocess.run(["git", *GIT_ID, "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def _age_tree(folder: Path) -> None:
    for dirpath, _dirs, names in os.walk(folder):
        for name in names:
            os.utime(os.path.join(dirpath, name), (HOUR_AGO, HOUR_AGO))


def _fwd(path: Path) -> str:
    return str(path).replace("\\", "/")


def _setup(tmp_path, extra_files=None):
    """main repo (a.txt committed) and a linked copy `wt` with a `.tools` folder of plain files, all aged 1 h."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "feat/own", str(wt))
    (wt / ".tools").mkdir()
    (wt / ".tools" / "resin-slice.exe").write_bytes(b"x" * 16)
    (wt / ".tools" / "readme.txt").write_text("tool\n", encoding="utf-8")
    for rel, data in (extra_files or {}).items():
        (wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (wt / rel).write_bytes(data)
    _age_tree(wt)
    return repo, wt


def _cfg(proj: Path, extra=None):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(extra or {}), encoding="utf-8")
    return config.load(proj)


def _check(cmd, cfg, cwd):
    return guard.check(cmd, cfg, cwd=str(cwd))[0]


def test_folder_inside_linked_copy_allowed(tmp_path):
    repo, wt = _setup(tmp_path)
    cfg = _cfg(repo)
    assert _check(f'rm -rf "{_fwd(wt)}/.tools"', cfg, repo)


def test_main_copy_folder_refused(tmp_path):
    repo, _wt = _setup(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "x.txt").write_text("keep\n", encoding="utf-8")
    assert not _check(f'rm -rf "{_fwd(repo)}/docs"', _cfg(repo), repo)


def test_copy_folder_itself_refused(tmp_path):
    repo, wt = _setup(tmp_path)
    # the copy folder as a whole is removed by worktree_remove.sh, not by a plain rm
    assert not guard.worktree_inner_allowed(f'rm -rf "{_fwd(wt)}"', str(repo), _cfg(repo))


def test_path_outside_copies_refused(tmp_path):
    repo, _wt = _setup(tmp_path)
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "f.txt").write_text("x\n", encoding="utf-8")
    assert not _check(f'rm -rf "{_fwd(other)}"', _cfg(repo), repo)


def test_copy_with_model_file_refused(tmp_path):
    repo, wt = _setup(tmp_path, {"scene/miniature.stl": b"solid x\n"})
    cfg = _cfg(repo)
    assert not guard.worktree_inner_allowed(f'rm -rf "{_fwd(wt)}/scene"', str(repo), cfg)
    assert not guard.worktree_inner_allowed(f'rm -rf "{_fwd(wt)}/scene/miniature.stl"', str(repo), cfg)
    assert guard.worktree_inner_allowed(f'rm -rf "{_fwd(wt)}/.tools"', str(repo), cfg)


def test_live_copy_refused(tmp_path):
    repo, wt = _setup(tmp_path)
    (wt / ".tools" / "readme.txt").write_text("fresh\n", encoding="utf-8")  # changed now
    (wt / "a.txt").write_text("fresh\n", encoding="utf-8")                  # tracked, changed now
    assert not guard.worktree_inner_allowed(f'rm -rf "{_fwd(wt)}/.tools"', str(repo), _cfg(repo))


def test_not_a_linked_copy_refused(tmp_path):
    repo, _wt = _setup(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "f.txt").write_text("x\n", encoding="utf-8")
    assert not guard.worktree_inner_allowed(f'rm -rf "{_fwd(plain)}"', str(repo), _cfg(repo))


def test_page_check_profile_is_not_archived_and_not_secret(tmp_path):
    repo, wt = _setup(tmp_path)
    profile = wt / "--port" / "page-check-v8tvgqpd" / "Default"
    profile.mkdir(parents=True)
    (profile / "Account Web Data").write_bytes(b"sqlite")
    (profile / "Login Data").write_bytes(b"sqlite")
    assert archive_evidence.page_check_profile("--port/page-check-v8tvgqpd/Default/Account Web Data")
    assert archive_evidence.page_check_profile("output/page-check-1/Default/Login Data")
    # the owner's own secret-like name is still refused
    assert not archive_evidence.page_check_profile("secrets/page-check-1/Default/Login Data")
    assert not archive_evidence.page_check_profile("--port/page-check-1/Default")
    cfg = type("Cfg", (), {"get": lambda self, k: 200 if k == "guard.archive_max_mb" else None,
                           "path": lambda self, k: repo / "output" / "archive"})()
    ok, text = archive_evidence.save_worktree(cfg, str(wt))
    assert ok, text
    assert "page-check profiles not archived, removed with the copy: 2 files" in text
    assert archive_evidence.worktree_archived(cfg, str(wt))
    tars = list((repo / "output" / "archive").glob("*.tar"))
    assert not tars or b"Account Web Data" not in tars[0].read_bytes()


def test_tar_with_model_file_refused(tmp_path):
    repo, wt = _setup(tmp_path, {"scene/miniature.stl": b"solid x\n"})
    cfg = _cfg(repo, {"hooks.model_extensions": ["stl"]})
    assert not _check(f'tar -cf "{_fwd(tmp_path)}/out.tar" "{_fwd(wt)}/scene/miniature.stl"', cfg, repo)


def test_robocopy_and_xcopy_with_model_file_refused(tmp_path):
    repo, wt = _setup(tmp_path, {"scene/miniature.stl": b"solid x\n"})
    cfg = _cfg(repo, {"hooks.model_extensions": ["stl"]})
    assert not _check(f'xcopy "{_fwd(wt)}/scene/miniature.stl" "{_fwd(tmp_path)}/copy/"', cfg, repo)
    assert not _check(f'robocopy "{_fwd(wt)}/scene" "{_fwd(tmp_path)}/copy" miniature.stl', cfg, repo)
