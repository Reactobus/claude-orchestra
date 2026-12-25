# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""Task 676 (0.10.63): a compound command whose only extra parts are harmless (`cd` into the repository, `date`,
`echo`, `| tail`, `2>&1`, `;`, `&&`) gets the decision of the single git command. The redirection `2>&1` was read as
branch names ('2' and '1'), so `git branch -D merged-b 2>&1 | tail -1` was refused although the branch is merged.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_git_owner_yes as base  # noqa: E402
import cmdparse  # noqa: E402

_cfg, _repo, _transcript, _owner, _pre = base._cfg, base._repo, base._transcript, base._owner, base._pre
import guard  # noqa: E402


def _check(cfg, tr, cmd, cwd):
    return guard.check(cmd, cfg, cwd, _pre(cmd, tr))[0]


def test_redirection_digits_are_not_arguments():
    pipes = cmdparse.expand("git branch -D merged-b 2>&1 | tail -1")
    words = [w[0] for w in pipes[0][0]]
    assert words == ["git", "branch", "-D", "merged-b", "1"]  # the fd '2' is dropped; '1' is the redirection target


def test_single_merged_delete_with_redirection_allowed(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _transcript(tmp_path, [_owner("ok")])
    assert _check(cfg, tr, "git branch -D merged-b 2>&1 | tail -1", str(repo)) is True


def test_chain_with_merged_delete_allowed(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _transcript(tmp_path, [_owner("ok")])
    for cmd in [
        "date +%H:%M:%S && git branch -D merged-b 2>&1 | tail -1",
        f'cd "{repo}" && git branch -D merged-b 2>&1 | tail -1',
        f'cd "{repo}" && git branch -D merged-b',
        "echo start; git branch -D merged-b > /dev/null 2>&1; echo done",
    ]:
        assert _check(cfg, tr, cmd, str(repo)) is True, cmd


def test_chain_with_unmerged_delete_refused_without_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _transcript(tmp_path, [_owner("ok, go on")])
    for cmd in [
        "date && git branch -D open-b 2>&1 | tail -1",
        f'cd "{repo}" && git branch -D open-b 2>&1 | tail -1',
    ]:
        assert _check(cfg, tr, cmd, str(repo)) is False, cmd


def test_chain_with_reset_hard_refused_even_with_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = base._tr(tmp_path, "Yes, all", f"Delete branch merged-b and reset the repository in {repo}?")
    assert _check(cfg, tr, "git branch -D merged-b 2>&1 | tail -1 && git reset --hard", str(repo)) is False


def test_chain_with_worktree_remove_gets_the_single_command_decision(tmp_path):
    # a real worktree whose files are old (not live): the single command is allowed, so is the chain with harmless parts
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    copy = tmp_path / "copy"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(copy)], check=True)
    old = time.time() - 3 * 3600
    for root, dirs, files in os.walk(copy):
        if ".git" in dirs:
            dirs.remove(".git")
        for f in files:
            os.utime(os.path.join(root, f), (old, old))
    tr = _transcript(tmp_path, [_owner("ok")])
    single = _check(cfg, tr, f'git worktree remove "{copy}"', str(repo))
    assert _check(cfg, tr, f'date && git worktree remove "{copy}" 2>&1 | tail -1', str(repo)) is single
    assert _check(cfg, tr, f'git worktree remove "{copy}" && git branch -D merged-b', str(repo)) is single
