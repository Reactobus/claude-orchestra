# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""guard.py: a branch squash-merged into origin/main is deleted without a yes (0.10.36).

A squash merge puts the branch's changes into origin/main as one new commit, so the branch is not an ancestor of
origin/main and its commits are not the same patches. The branch counts as merged when, for every file it changed
against the merge-base, the file in origin/main equals the file at the branch's end (a deleted file must be absent).
Any git error, or a file that differs, keeps the owner's yes needed.

0.10.48: a later commit on origin/main to the same files no longer breaks the check. The branch also counts as merged
when one commit of origin/main has the same patch as the branch's whole diff (patch-id), or when git cherry marks all
its commits `-`. A branch with one commit more than main has is still not merged. The commit message is never read.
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


def test_squash_patch_stays_merged_after_main_moved_on_the_same_file(tmp_path):
    """0.10.48: main changed a.txt after the squash. The squash commit still carries the branch's patch (patch-id),
    so the branch counts as merged; the content check alone would not see it."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("3\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "later change on main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._squash_merged("sq", str(repo)) is False
    assert guard._squash_patch_merged("sq", str(repo)) is True
    assert guard._merged_into_origin("sq", str(repo)) is True


def test_branch_with_commit_missing_from_origin_main_is_not_merged(tmp_path):
    """The squash is there, but the branch got one more commit after it: its patch is not in origin/main."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("3\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "later change on main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    (repo / "d.txt").write_text("d\n", encoding="utf-8")
    _git(repo, "add", "d.txt")
    _git(repo, "commit", "-q", "-m", "unsquashed work")
    assert guard._merged_into_origin("sq", str(repo)) is False
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D sq", cfg, str(repo), None)[0] is False


def _plain_repo(tmp_path):
    """main (a.txt, c.txt) and branch `sq` with two commits; main has NOT taken any of them (no squash)."""
    repo = tmp_path / "plain"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "a.txt", "c.txt")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "-b", "sq")
    (repo / "a.txt").write_text("2\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "work 1")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "work 2")
    return repo


def test_branch_cherry_picked_commit_by_commit_is_merged(tmp_path):
    """Every commit of the branch is on origin/main as the same patch (git cherry marks all `-`), no squash."""
    repo = _plain_repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "z.txt").write_text("z\n", encoding="utf-8")  # main moves first: the picks are new commits, not sq itself
    _git(repo, "add", "z.txt")
    _git(repo, "commit", "-q", "-m", "other work on main")
    _git(repo, "cherry-pick", "sq~1")
    _git(repo, "cherry-pick", "sq")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._all_cherry_in_origin("sq", str(repo)) is True
    assert guard._merged_into_origin("sq", str(repo)) is True


def test_unmerged_branch_is_not_merged_even_with_task_number_in_main_message(tmp_path):
    """No commit of origin/main has the branch's patch. A main commit that names the branch or a task number in its
    message proves nothing: the check reads the content, not the text."""
    repo = _plain_repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "x.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "x.txt")
    _git(repo, "commit", "-q", "-m", "squash sq (676)")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._all_cherry_in_origin("sq", str(repo)) is False
    assert guard._squash_patch_merged("sq", str(repo)) is False
    assert guard._merged_into_origin("sq", str(repo)) is False
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D sq", cfg, str(repo), None)[0] is False


def test_branch_deleting_a_file_that_main_later_restored_is_merged_by_patch(tmp_path):
    """0.10.48: the same class as a later change on main - the squash commit keeps the branch's patch (the
    content check alone would say no). Whether a later change on main may keep the branch deletable is the owner's call."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    (repo / "c.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "c.txt")
    _git(repo, "commit", "-q", "-m", "c back on main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._squash_merged("sq", str(repo)) is False
    assert guard._merged_into_origin("sq", str(repo)) is True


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


def test_squash_reverted_later_on_main_stays_merged(tmp_path):
    """0.10.48, a decided behaviour: the squash commit's patch stays in origin/main's history even when a later commit
    reverts it. The branch counts as merged; the work is recoverable from main's history."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    _git(repo, "revert", "--no-edit", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "sq")
    assert guard._squash_merged("sq", str(repo)) is False
    assert guard._merged_into_origin("sq", str(repo)) is True


def test_squash_with_checklist_on_branch_is_merged(tmp_path):
    """0.10.59 (task 676): the branch also holds the agent's journal (Tasks/). The squash commit on main has only the
    code, so the journal file is not in main: it must not block the squash check."""
    repo = _repo(tmp_path)
    (repo / "Tasks" / "676").mkdir(parents=True)
    (repo / "Tasks" / "676" / "CHECKLIST.md").write_text("journal\n", encoding="utf-8")
    _git(repo, "add", "Tasks/676/CHECKLIST.md")
    _git(repo, "commit", "-q", "-m", "journal only")
    assert guard._squash_merged("sq", str(repo)) is True
    assert guard._merged_into_origin("sq", str(repo)) is True
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D sq", cfg, str(repo), None)[0] is True


def test_squash_after_conflict_resolution_with_checklist_is_merged(tmp_path):
    """0.10.59 (task 676): main moved on and the squash commit holds the branch's line plus main's other line (a
    resolved conflict): the files differ, so the task number and the content check must carry it. The branch has a
    journal file too."""
    repo = _repo(tmp_path)
    _git(repo, "branch", "-m", "sq", "feat/676-conflict")
    (repo / "Tasks" / "676").mkdir(parents=True)
    (repo / "Tasks" / "676" / "CHECKLIST.md").write_text("journal\n", encoding="utf-8")
    _git(repo, "add", "Tasks/676/CHECKLIST.md")
    _git(repo, "commit", "-q", "-m", "journal only")
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("2\nmain line\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "squash 676 with main's other work")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "feat/676-conflict")
    assert guard._squash_merged("feat/676-conflict", str(repo)) is False
    assert guard._merged_into_origin("feat/676-conflict", str(repo)) is True


def test_unmerged_code_is_not_merged_even_with_checklist_and_task_number(tmp_path):
    """0.10.59 (task 676): a journal file does not lift the ban: code the main does not have is still refused."""
    repo = _repo(tmp_path)
    _git(repo, "branch", "-m", "sq", "feat/676-unsquashed")
    (repo / "Tasks" / "676").mkdir(parents=True)
    (repo / "Tasks" / "676" / "CHECKLIST.md").write_text("journal\n", encoding="utf-8")
    (repo / "d.txt").write_text("d\n", encoding="utf-8")
    _git(repo, "add", "Tasks/676/CHECKLIST.md", "d.txt")
    _git(repo, "commit", "-q", "-m", "676 unsquashed code")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "676 squash of something else")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "feat/676-unsquashed")
    assert guard._merged_into_origin("feat/676-unsquashed", str(repo)) is False
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D feat/676-unsquashed", cfg, str(repo), None)[0] is False


def _journal_only_branch(tmp_path, main_has_same_file: bool):
    """0.10.59 (task 676, review): branch feat/803-doc changes only Tasks/803/CHECKLIST.md (no code). origin/main has
    that file with the same content when main_has_same_file, otherwise it does not have it."""
    repo = tmp_path / "work"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feat/803-doc")
    (repo / "Tasks" / "803").mkdir(parents=True)
    (repo / "Tasks" / "803" / "CHECKLIST.md").write_text("journal 803\n", encoding="utf-8")
    _git(repo, "add", "Tasks/803/CHECKLIST.md")
    _git(repo, "commit", "-q", "-m", "803 journal")
    _git(repo, "checkout", "-q", "main")
    if main_has_same_file:
        (repo / "Tasks" / "803").mkdir(parents=True)
        (repo / "Tasks" / "803" / "CHECKLIST.md").write_text("journal 803\n", encoding="utf-8")
        _git(repo, "add", "Tasks/803/CHECKLIST.md")
        _git(repo, "commit", "-q", "-m", "803 journal on main")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "feat/803-doc")
    return repo


def test_journal_only_branch_not_in_main_is_blocked(tmp_path):
    """0.10.59 review (task 676): a branch with only a journal file (no code) is not merged while main lacks that file:
    deleting it would lose the journal. The ban stays."""
    repo = _journal_only_branch(tmp_path, main_has_same_file=False)
    assert guard._merged_into_origin("feat/803-doc", str(repo)) is False
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D feat/803-doc", cfg, str(repo), None)[0] is False


def test_journal_only_branch_with_same_file_on_main_is_allowed(tmp_path):
    """0.10.59 review (task 676): the same journal file is in origin/main with the same content: merged, no yes."""
    repo = _journal_only_branch(tmp_path, main_has_same_file=True)
    assert guard._merged_into_origin("feat/803-doc", str(repo)) is True
    cfg = _cfg(tmp_path)
    assert guard.check("git branch -D feat/803-doc", cfg, str(repo), None) == (True, "")
