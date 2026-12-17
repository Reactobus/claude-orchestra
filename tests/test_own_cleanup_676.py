"""0.10.52 (task 676): clean-up of the agent's own work without a yes.

1) A branch squash-merged into origin/main, whose squash commit carries other work too (version bump, CHANGELOG, a
   changed line of the same file), counts as merged when the task number of the branch name is in origin/main's log
   after the merge-base AND every change of the branch is in origin/main as content. `git branch -D` then needs no yes.
2) A folder of `hooks.agent_test_dirs` (`<N>` = one folder name) is deleted recursively without a yes; the root, a
   folder two levels down, a mask, and folders outside the template stay blocked.
"""
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

from config import load  # noqa: E402
import guard  # noqa: E402

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *GIT_ID, *args], check=True, capture_output=True, text=True).stdout


def write(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def make_repo(tmp_path: Path) -> Path:
    """main with lib.rs; branch perf/706-ch3a changes lib.rs (b -> B2, adds new1) and adds util.txt."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "lib.rs", "a\nb\nc\nd\n")
    commit(repo, "init")
    git(repo, "checkout", "-q", "-b", "perf/706-ch3a")
    write(repo, "lib.rs", "a\nB2\nc\nnew1\nd\n")
    write(repo, "util.txt", "x\n")
    commit(repo, "perf: branch work")
    git(repo, "checkout", "-q", "main")
    return repo


def publish_main(repo: Path, message: str) -> None:
    """The squash-like commit on main: the branch's lines plus other work and a version bump, then origin/main is set."""
    commit(repo, message)
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


def squash_with_other_work(repo: Path, message: str = "feat: islands (706 ch3a, 0.2.0)") -> None:
    write(repo, "lib.rs", "other\na\nB2\nc\nnew1\nd\n")
    write(repo, "util.txt", "x\n")
    write(repo, "VERSION", "0.2.0\n")
    publish_main(repo, message)


def cfg_for(tmp_path: Path, **hooks):
    proj = tmp_path / "proj"
    (proj / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "hooks" / "delete-allow.txt").write_text(str(proj / "scratch") + "/\n", encoding="utf-8")
    (proj / "output" / "orchestrator").mkdir(parents=True, exist_ok=True)
    settings = {"hooks": {"model_extensions": ["stl", "obj", "3mf"], **hooks}}
    (proj / ".claude" / "orchestra.json").write_text(__import__("json").dumps(settings), encoding="utf-8")
    return load(proj), proj


# --- 1) squash merge with other work


def test_squash_with_other_work_branch_delete_needs_no_yes(tmp_path):
    repo = make_repo(tmp_path)
    squash_with_other_work(repo)
    c, _ = cfg_for(tmp_path)
    assert guard.check("git branch -D perf/706-ch3a", c, cwd=str(repo)) == (True, "")


def test_unmerged_branch_edit_still_blocked(tmp_path):
    repo = make_repo(tmp_path)
    # main takes the squash, but without the branch's new line: the branch carries work main lacks
    write(repo, "lib.rs", "other\na\nB2\nc\nd\n")
    write(repo, "util.txt", "x\n")
    publish_main(repo, "feat: islands (706 ch3a, 0.2.0)")
    c, _ = cfg_for(tmp_path)
    ok, reason = guard.check("git branch -D perf/706-ch3a", c, cwd=str(repo))
    assert not ok and "destructive" in reason


def test_branch_without_task_number_in_main_log_blocked(tmp_path):
    repo = make_repo(tmp_path)
    squash_with_other_work(repo, message="feat: islands (no task named)")
    c, _ = cfg_for(tmp_path)
    ok, reason = guard.check("git branch -D perf/706-ch3a", c, cwd=str(repo))
    assert not ok and "destructive" in reason


def test_number_must_be_whole_number(tmp_path):
    repo = make_repo(tmp_path)
    squash_with_other_work(repo, message="feat: islands (7060 ch3a)")
    c, _ = cfg_for(tmp_path)
    ok, _reason = guard.check("git branch -D perf/706-ch3a", c, cwd=str(repo))
    assert not ok


def test_removed_line_still_in_main_blocked(tmp_path):
    repo = make_repo(tmp_path)
    # main keeps line b, which the branch removed: the removal is not in main
    write(repo, "lib.rs", "a\nb\nB2\nc\nnew1\nd\n")
    write(repo, "util.txt", "x\n")
    publish_main(repo, "feat: islands (706 ch3a)")
    c, _ = cfg_for(tmp_path)
    ok, _reason = guard.check("git branch -D perf/706-ch3a", c, cwd=str(repo))
    assert not ok


def test_file_only_in_branch_blocked(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, "lib.rs", "other\na\nB2\nc\nnew1\nd\n")
    publish_main(repo, "feat: islands (706 ch3a)")  # util.txt is not in main
    c, _ = cfg_for(tmp_path)
    ok, _reason = guard.check("git branch -D perf/706-ch3a", c, cwd=str(repo))
    assert not ok


def test_branch_name_without_number_is_not_lifted(tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "branch", "fix/public-push-text", "perf/706-ch3a")
    squash_with_other_work(repo)
    c, _ = cfg_for(tmp_path)
    ok, _reason = guard.check("git branch -D fix/public-push-text", c, cwd=str(repo))
    assert not ok


# --- 2) agent test folders of hooks.agent_test_dirs


def test_agent_test_folder_deleted_without_yes(tmp_path):
    proj_root = (tmp_path / "tests").as_posix()
    c, _ = cfg_for(tmp_path, agent_test_dirs=[f"{proj_root}/<N>"])
    for cmd in [
        f'rm -rf "{proj_root}/732"',
        f'Remove-Item -Recurse -Force "{proj_root}/732"',
    ]:
        assert guard.check(cmd, c) == (True, ""), cmd


def test_agent_test_folder_refusals(tmp_path):
    proj_root = (tmp_path / "tests").as_posix()
    c, proj = cfg_for(tmp_path, agent_test_dirs=[f"{proj_root}/<N>"])
    refused = [
        f'rm -rf "{proj_root}"',  # the root itself
        f'rm -rf "{proj_root}/732/sub"',  # two levels down
        f'rm -rf "{proj_root}/*"',  # a mask
        f'rm -rf "{proj_root}/732/../../models"',  # `..`
        f'rm -rf "{proj.as_posix()}/models/x"',  # a user folder outside the zone
    ]
    for cmd in refused:
        ok, reason = guard.check(cmd, c)
        assert not ok and "recursive deletion" in reason, cmd


def test_agent_test_dirs_empty_changes_nothing(tmp_path):
    c, _ = cfg_for(tmp_path)
    proj_root = (tmp_path / "tests").as_posix()
    ok, _reason = guard.check(f'rm -rf "{proj_root}/732"', c)
    assert not ok
