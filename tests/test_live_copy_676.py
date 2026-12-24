# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""0.10.53 (task 676): `git worktree remove` refuses a live copy, with or without --force.

A copy is live when a file in it (the `.git` entry aside) changed no earlier than `guard.live_copy_minutes` ago.
The archive patch does not lift the refusal; the owner's yes naming the folder does. A folder with more than
LIVE_FILE_CAP files, or one that cannot be read, is refused (fail closed). Tests: fresh file refused, all files old
allowed, --force with an archived patch and a fresh file refused, the owner's yes naming the folder lifts it.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import config  # noqa: E402
import guard  # noqa: E402
import owner_approval  # noqa: E402

GIT_ID = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
HOUR_AGO = time.time() - 3600


def _git(cwd, *args):
    done = subprocess.run(["git", *GIT_ID, "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return done.stdout


def _bytes(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, check=True).stdout


def _age(path: Path, when: float) -> None:
    os.utime(path, (when, when))


def _repo_with_copy(tmp_path):
    """main repo with a.txt; a worktree wt on branch feat/live with a changed a.txt. Every file is aged 1 h unless
    a test makes one fresh."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "feat/live", str(wt))
    (wt / "a.txt").write_text("changed\n", encoding="utf-8")
    _age(wt / "a.txt", HOUR_AGO)
    return repo, wt


def _cfg(proj: Path):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({}), encoding="utf-8")
    return config.load(proj)


def _archive(proj: Path, data: bytes) -> None:
    folder = proj / "output" / "archive"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "wt.patch").write_bytes(data)


def test_default_minutes_is_30(tmp_path):
    assert _cfg(tmp_path / "proj").get("guard.live_copy_minutes") == 30


def test_fresh_file_is_refused(tmp_path):
    repo, wt = _repo_with_copy(tmp_path)
    (wt / "b.txt").write_text("writing now\n", encoding="utf-8")  # changed just now
    why = guard.worktree_live(str(wt), 30)
    assert why is not None and "b.txt" in why and "0 min ago" in why
    allowed, reason = guard.check(f"git worktree remove {wt}", _cfg(tmp_path / "proj"), cwd=str(repo))
    assert allowed is False
    assert "worktree remove refused" in reason and "b.txt" in reason


def test_all_files_old_is_allowed(tmp_path):
    repo, wt = _repo_with_copy(tmp_path)
    assert guard.worktree_live(str(wt), 30) is None
    assert guard.check(f"git worktree remove {wt}", _cfg(tmp_path / "proj"), cwd=str(repo)) == (True, "")


def test_force_with_archived_patch_and_fresh_file_is_refused(tmp_path):
    repo, wt = _repo_with_copy(tmp_path)
    proj = tmp_path / "proj"
    _archive(proj, _bytes(wt, "diff", "HEAD", "--binary", "--no-color"))  # the archive has the same patch
    (wt / "b.txt").write_text("fresh\n", encoding="utf-8")
    _age(wt / "b.txt", time.time() - 60)  # 1 min ago: the archive must not lift the refusal
    allowed, reason = guard.check(f"git worktree remove --force {wt}", _cfg(proj), cwd=str(repo))
    assert allowed is False
    assert "b.txt" in reason


def test_owner_yes_naming_the_folder_lifts_a_live_copy(tmp_path, monkeypatch):
    repo, wt = _repo_with_copy(tmp_path)
    (wt / "b.txt").write_text("fresh\n", encoding="utf-8")
    cfg = _cfg(tmp_path / "proj")
    seen = []

    def named(payload, cfg_, names, now=None):  # the owner's yes is checked elsewhere; here: which names were asked
        seen.append(list(names))
        return True

    monkeypatch.setattr(owner_approval, "named_approved", named)
    allowed, _reason = guard.check(f"git worktree remove {wt}", cfg, cwd=str(repo))
    assert allowed is True
    assert seen == [[str(wt)]]  # the yes must name exactly this folder


def test_too_many_files_is_refused(tmp_path, monkeypatch):
    repo, wt = _repo_with_copy(tmp_path)
    for i in range(5):
        p = wt / f"f{i}.txt"
        p.write_text("x\n", encoding="utf-8")
        _age(p, HOUR_AGO)
    monkeypatch.setattr(guard, "LIVE_FILE_CAP", 3)
    why = guard.worktree_live(str(wt), 30)
    assert why is not None and "more than 3 files" in why


def test_missing_folder_is_refused(tmp_path):
    why = guard.worktree_live(str(tmp_path / "no-such-copy"), 30)
    assert why is not None and "cannot be read" in why


def test_minutes_threshold(tmp_path):
    repo, wt = _repo_with_copy(tmp_path)
    now = time.time()
    _age(wt / "a.txt", now - 40 * 60)
    assert guard.worktree_live(str(wt), 30, now=now) is None  # 40 min ago: not live
    _age(wt / "a.txt", now - 10 * 60)
    why = guard.worktree_live(str(wt), 30, now=now)
    assert why is not None and "10 min ago" in why


def _origin_main(repo: Path) -> None:
    """origin/main points at the main HEAD (as after a fetch)."""
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def test_ignored_folder_is_not_read(tmp_path):
    # 0.10.53 (task 676): .venv and other ignored files are not listed; only tracked and untracked files count
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _origin_main(repo)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "feat/venv", str(wt))
    (wt / "a.txt").write_text("changed\n", encoding="utf-8")  # dirty: the clean-copy exemption does not apply
    _age(wt / "a.txt", HOUR_AGO)
    _age(wt / ".gitignore", HOUR_AGO)  # the tracked files of the copy are old too
    venv = wt / ".venv" / "lib"
    venv.mkdir(parents=True)
    for i in range(25000):
        p = venv / f"m{i}.pyc"
        p.write_bytes(b"")
        _age(p, HOUR_AGO)
    (venv / "fresh.pyc").write_bytes(b"")  # one fresh ignored file
    assert guard.worktree_live(str(wt), 30) is None


def test_clean_copy_on_main_commit_passes_with_fresh_files(tmp_path):
    repo, wt = _repo_with_copy(tmp_path)
    _git(wt, "checkout", "-q", "--", "a.txt")  # back to the committed content: clean
    _origin_main(repo)
    _age(wt / "a.txt", time.time())  # fresh file, but nothing to lose
    assert guard.worktree_live(str(wt), 30) is None
    assert guard.check(f"git worktree remove {wt}", _cfg(tmp_path / "proj"), cwd=str(repo)) == (True, "")


def test_commit_outside_main_with_fresh_file_is_refused(tmp_path):
    repo, wt = _repo_with_copy(tmp_path)
    _git(wt, "checkout", "-q", "--", "a.txt")
    _origin_main(repo)  # origin/main is the main HEAD; the commit below is not in it
    (wt / "a.txt").write_text("committed outside main\n", encoding="utf-8")
    _git(wt, "commit", "-q", "-am", "work outside main")
    _age(wt / "a.txt", time.time())
    why = guard.worktree_live(str(wt), 30)
    assert why is not None and "a.txt" in why
    allowed, reason = guard.check(f"git worktree remove {wt}", _cfg(tmp_path / "proj"), cwd=str(repo))
    assert allowed is False and "a.txt" in reason


def test_git_error_is_refused(tmp_path, monkeypatch):
    repo, wt = _repo_with_copy(tmp_path)
    monkeypatch.setattr(guard, "_git_out", lambda folder, *args: None)
    why = guard.worktree_live(str(wt), 30)
    assert why is not None and "refused" in why


def _squashed_copy(tmp_path):
    """0.10.59 (task 676): branch feat/676-sq in copy wt has a code commit and a journal commit (Tasks/); main took
    only the code as one squash commit, and origin/main points at it. The copy's HEAD is not an ancestor of main."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "feat/676-sq", str(wt))
    (wt / "a.txt").write_text("two\n", encoding="utf-8")
    _git(wt, "commit", "-q", "-am", "676 code")
    (wt / "Tasks" / "676").mkdir(parents=True)
    (wt / "Tasks" / "676" / "CHECKLIST.md").write_text("journal\n", encoding="utf-8")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", "676 journal")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "squash 676")
    _origin_main(repo)
    return repo, wt


def test_squash_merged_copy_with_fresh_journal_is_removable(tmp_path):
    repo, wt = _squashed_copy(tmp_path)
    _age(wt / "Tasks" / "676" / "CHECKLIST.md", time.time())  # the agent has just written its journal
    assert guard.worktree_live(str(wt), 30) is None
    assert guard.check(f"git worktree remove {wt}", _cfg(tmp_path / "proj"), cwd=str(repo)) == (True, "")


def test_squash_merged_copy_with_fresh_uncommitted_code_is_refused(tmp_path):
    repo, wt = _squashed_copy(tmp_path)
    (wt / "a.txt").write_text("not saved\n", encoding="utf-8")
    _age(wt / "a.txt", time.time())
    _age(wt / "Tasks" / "676" / "CHECKLIST.md", HOUR_AGO)  # the journal is old: only the code is the fresh change
    why = guard.worktree_live(str(wt), 30)
    assert why is not None and "a.txt" in why
