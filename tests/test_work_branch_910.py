# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""0.10.66: the project's work branch is a second merged-into ref next to origin/main.

A branch merged only into origin/<work branch> counts as merged (no yes for its clean-up). Without the setting, with an
empty or malformed name, or without the file, the rule is the old one: origin/main only. Force push, reset --hard and
the other refused operations are not changed by the work branch.
"""
import json
import subprocess
import sys
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import cmdparse  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402
import part_done_nudge  # noqa: E402


def _proj(tmp_path, settings=None, files=None):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings or {}), encoding="utf-8")
    for rel, text in (files or {}).items():
        target = proj / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return config.load(proj)


def _repo(tmp_path):
    """main has a.txt and c.txt; origin/main points at main. Branch `sq` edits a.txt, adds b.txt, deletes c.txt.
    The dev branch gets one squash commit of sq (the same final content); origin/dev points at it. So `sq` is merged
    into origin/dev only, not into origin/main."""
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
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "sq")
    (repo / "a.txt").write_text("2\n", encoding="utf-8")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    git("rm", "-q", "c.txt")
    git("add", "a.txt", "b.txt")
    git("commit", "-q", "-m", "work 1")
    git("checkout", "-q", "-b", "dev", "main")
    git("merge", "-q", "--squash", "sq")
    git("commit", "-q", "-m", "squash sq")
    git("update-ref", "refs/remotes/origin/dev", "HEAD")
    git("checkout", "-q", "main")
    return repo


def _lift(cmd, repo, cfg):
    return guard.git_lift(cmdparse.expand(cmd), str(repo), cmd, cfg)


# --- the work branch name

def test_no_setting_is_main(tmp_path):
    assert config.work_branch(_proj(tmp_path)) == "main"
    assert config.merge_bases(_proj(tmp_path)) == ("origin/main",)


def test_setting_name_is_used(tmp_path):
    cfg = _proj(tmp_path, {"git": {"work_branch": "dev"}})
    assert config.work_branch(cfg) == "dev"
    assert config.merge_bases(cfg) == ("origin/main", "origin/dev")


def test_file_setting_is_read_first_line(tmp_path):
    cfg = _proj(tmp_path, {"git": {"work_branch_file": "state/wb.txt"}}, {"state/wb.txt": "feature/x\nignored\n"})
    assert config.work_branch(cfg) == "feature/x"


def test_branch_file_next_to_board_is_read_without_setting(tmp_path):
    cfg = _proj(tmp_path, {}, {"output/orchestrator/branch.txt": "dev\n"})
    assert config.work_branch(cfg) == "dev"


def test_setting_name_wins_over_file(tmp_path):
    cfg = _proj(tmp_path, {"git": {"work_branch": "dev"}}, {"output/orchestrator/branch.txt": "other\n"})
    assert config.work_branch(cfg) == "dev"


def test_missing_file_with_key_is_main(tmp_path):
    cfg = _proj(tmp_path, {"git": {"work_branch_file": "nope.txt"}})
    assert config.work_branch(cfg) == "main"


def test_empty_file_is_main(tmp_path):
    cfg = _proj(tmp_path, {}, {"output/orchestrator/branch.txt": ""})
    assert config.work_branch(cfg) == "main"


def test_malformed_names_are_main(tmp_path):
    for bad in ("dev branch", "-x", "../x", "dev;rm", "dev\u00e9", "$(x)"):
        cfg = _proj(tmp_path / bad.encode("utf-8").hex()[:16], {"git": {"work_branch": bad}})
        assert config.work_branch(cfg) == "main", bad


def test_no_config_is_main():
    assert config.work_branch(None) == "main"


# --- the merged check

def test_branch_merged_only_into_work_branch(tmp_path):
    repo = _repo(tmp_path)
    assert guard._merged_into_origin("sq", str(repo)) is False
    assert guard._merged_into_origin("sq", str(repo), ("origin/main", "origin/dev")) is True


def test_lift_of_dev_merged_branch_needs_no_yes(tmp_path):
    repo = _repo(tmp_path)
    cfg = _proj(tmp_path, {"git": {"work_branch": "dev"}})
    assert _lift("git branch -D sq", repo, cfg) == []


def test_lift_of_dev_merged_branch_still_needs_yes_without_setting(tmp_path):
    repo = _repo(tmp_path)
    assert _lift("git branch -D sq", repo, _proj(tmp_path / "plain")) == ["sq", str(repo)]


def test_unmerged_branch_needs_yes_with_work_branch(tmp_path):
    repo = _repo(tmp_path)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.t"]
    subprocess.run([*git, "checkout", "-q", "-b", "lonely", "main"], check=True, capture_output=True)
    (repo / "z.txt").write_text("z\n", encoding="utf-8")
    subprocess.run([*git, "add", "z.txt"], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", "lonely"], check=True, capture_output=True)
    subprocess.run([*git, "checkout", "-q", "main"], check=True, capture_output=True)
    cfg = _proj(tmp_path, {"git": {"work_branch": "dev"}})
    assert _lift("git branch -D lonely", repo, cfg) == ["lonely", str(repo)]


def test_malformed_setting_does_not_widen_the_check(tmp_path):
    repo = _repo(tmp_path)
    cfg = _proj(tmp_path, {"git": {"work_branch": "dev branch"}})
    assert _lift("git branch -D sq", repo, cfg) == ["sq", str(repo)]


def test_work_branch_without_origin_ref_is_like_main_only(tmp_path):
    """The file names dev, but origin/dev does not exist: the git error is not a pass. The answer is the same as with
    origin/main only (a branch merged into dev alone still needs the yes)."""
    repo = _repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "update-ref", "-d", "refs/remotes/origin/dev"], check=True,
                   capture_output=True)
    cfg = _proj(tmp_path, {}, {"output/orchestrator/branch.txt": "dev\n"})
    assert config.work_branch(cfg) == "dev"
    assert guard._merged_into_origin("sq", str(repo), config.merge_bases(cfg)) is False
    assert _lift("git branch -D sq", repo, cfg) == ["sq", str(repo)]


# --- refused operations stay refused with the work branch

def test_refused_git_operations_are_unchanged(tmp_path):
    repo = _repo(tmp_path)
    cfg = _proj(tmp_path, {"git": {"work_branch": "dev"}})
    assert _lift("git reset --hard", repo, cfg) is None
    assert _lift("git push --force origin dev", repo, cfg) is None
    assert _lift("git rebase main", repo, cfg) is None


def test_differential_only_dev_merged_branch_changes(tmp_path):
    """Old rule (no setting) and new rule (work branch dev) on the same repository: the only command whose answer
    changes is the deletion of the branch merged into dev. Each command of the list is either the same or refused in
    both (no refused command becomes allowed except that one)."""
    repo = _repo(tmp_path)
    old = _proj(tmp_path / "old")
    new = _proj(tmp_path / "new", {"git": {"work_branch": "dev"}})
    commands = [
        "git branch -D sq", "git branch -D main", "git branch -D nosuch", "git reset --hard", "git reset --hard HEAD~1",
        "git push --force", "git push -f origin main", "git rebase main", "git clean -fdx", "git checkout --force sq",
        "git stash clear", "git stash drop", "git filter-branch --all", "git commit --no-verify -m x",
        "git merge --no-ff sq", "git worktree remove --force /nonexistent",
    ]
    changed = []
    for cmd in commands:
        if _lift(cmd, repo, old) != _lift(cmd, repo, new):
            changed.append(cmd)
    assert changed == ["git branch -D sq"]


# --- the push hook

def test_push_pattern_follows_work_branch(tmp_path):
    dev = _proj(tmp_path, {"git": {"work_branch": "dev"}})
    plain = _proj(tmp_path / "p")
    push_dev, pushed_dev = part_done_nudge.push_res(dev)
    push_main, pushed_main = part_done_nudge.push_res(plain)
    assert push_dev.search("git push origin dev")
    assert pushed_dev.search("   abc..def  dev -> dev")
    assert not push_dev.search("git push origin main")
    assert push_main.search("git push origin main")
    assert pushed_main.search("abc..def  main -> main")
    assert not pushed_main.search("abc..def  dev -> dev")
