"""Guard of pushes to public repositories (hooks/impl/public_push.py).

Real temporary git repositories: the remote URL names a listed repository, the remote-tracking ref is set by hand.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import public_push as pp  # noqa: E402

REPO = "reactobus/claude-orchestra"


@pytest.fixture(autouse=True)
def plugin_data(tmp_path, monkeypatch):
    """The state folder of the hook and of the owner's script: a temporary one, never the real plugin data."""
    data = tmp_path / "plugin-data"
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(data))
    return data


class Cfg:
    def __init__(self, repos, words_file=""):
        self.values = {"public_push.repos": repos, "public_push.private_words_file": words_file}

    def get(self, key):
        return self.values.get(key)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Reactobus", GIT_AUTHOR_EMAIL="Reactobus@users.noreply.github.com",
               GIT_COMMITTER_NAME="Reactobus", GIT_COMMITTER_EMAIL="Reactobus@users.noreply.github.com")
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env).stdout


def commit(cwd, name, text, message="update"):
    (cwd / name).write_text(text, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-q", "-m", message)
    return git(cwd, "rev-parse", "HEAD").strip()


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "clone"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "remote", "add", "origin", f"https://github.com/{REPO}.git")
    base = commit(r, "a.txt", "one\n", "base")
    git(r, "update-ref", "refs/remotes/origin/main", base)
    return r


def test_repo_of_url_variants():
    assert pp.repo_of_url("https://github.com/Reactobus/claude-orchestra.git") == REPO
    assert pp.repo_of_url("git@github.com:Reactobus/claude-orchestra.git") == REPO
    assert pp.repo_of_url("/local/path") != REPO


def test_silent_without_listed_repos(repo):
    commit(repo, "b.txt", "two\n")
    assert pp.check_push("git push origin main", str(repo), Cfg([])) is None


def test_unlisted_repo_not_checked(repo):
    commit(repo, "b.txt", "two\n")
    assert pp.check_push("git push origin main", str(repo), Cfg(["someone/other"])) is None


def test_push_denied_until_main_session_approves(repo, capsys):
    commit(repo, "b.txt", "two\n")
    cfg = Cfg([REPO])
    reason = pp.check_push("git push origin main", str(repo), cfg)
    assert reason and "scripts/public_review.sh\" show" in reason

    assert pp.show(str(repo), f"{pp._rev(str(repo), 'origin/main')}..HEAD") == 0
    out = capsys.readouterr().out
    digest = out.split("SHOW-HASH: ")[1].split()[0]
    head = pp._rev(str(repo), "HEAD")
    base = pp._rev(str(repo), "origin/main")
    assert pp.approve(str(repo), f"{base}..{head}", "0" * 64) == 1  # wrong hash refused
    assert pp.approve(str(repo), f"{base}..{head}", digest) == 0
    assert pp.check_push("git push origin main", str(repo), cfg) is None


def test_head_moved_after_approval_blocks_again(repo, capsys):
    commit(repo, "b.txt", "two\n")
    base = pp._rev(str(repo), "origin/main")
    pp.show(str(repo), f"{base}..HEAD")
    digest = capsys.readouterr().out.split("SHOW-HASH: ")[1].split()[0]
    pp.approve(str(repo), f"{base}..HEAD", digest)
    commit(repo, "c.txt", "three\n")
    assert pp.check_push("git push origin main", str(repo), Cfg([REPO])) is not None


def test_approve_needs_show_first(repo):
    commit(repo, "b.txt", "two\n")
    base = pp._rev(str(repo), "origin/main")
    head = pp._rev(str(repo), "HEAD")
    assert pp.approve(str(repo), f"{base}..{head}", "abc") == 1


def test_private_word_in_history_blocks_even_if_removed_later(repo, tmp_path, capsys):
    words = tmp_path / "words.txt"
    words.write_text("# comment\nSecretPlace\n", encoding="utf-8")
    commit(repo, "leak.txt", "path SecretPlace/x\n")
    commit(repo, "leak.txt", "clean\n")
    reason = pp.check_push("git push origin main", str(repo), Cfg([REPO], str(words)))
    assert reason and "private word" in reason
    assert "SecretPlace" not in reason


def test_private_words_file_missing_is_silent(repo, tmp_path):
    commit(repo, "b.txt", "two\n")
    base = pp._rev(str(repo), "origin/main")
    pp.show(str(repo), f"{base}..HEAD")
    assert pp._private_words(str(tmp_path / "absent.txt")) == []


def test_subagent_cannot_approve(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "orchestra.json").write_text(
        json.dumps({"public_push": {"repos": [REPO]}}), encoding="utf-8")
    payload = {"tool_input": {"command": "bash scripts/public_review.sh approve . a..b abc"},
               "agent_id": "sub-1", "cwd": str(proj)}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(proj))
    res = subprocess.run([sys.executable, str(IMPL / "public_push.py")], input=json.dumps(payload).encode(),
                         capture_output=True, env=env)
    out = json.loads(res.stdout.decode("utf-8"))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_git_dash_C_selects_the_repository(repo, tmp_path):
    """The hook runs in the hook cwd, but `git -C <dir> push` pushes from <dir>: that is the repository checked."""
    commit(repo, "b.txt", "two\n")
    elsewhere = tmp_path / "not-a-repo"
    elsewhere.mkdir()
    cfg = Cfg([REPO])
    assert pp.check_push(f"git -C {repo} push origin main", str(elsewhere), cfg) is not None
    assert pp.check_push(f"cd {repo} && git push origin main", str(elsewhere), cfg) is not None


def test_refspec_source_is_the_pushed_commit(repo):
    """`git push origin <src>:main` pushes <src>, not HEAD: a clean <src> with no new commits is allowed."""
    base = pp._rev(str(repo), "origin/main")
    git(repo, "branch", "clean", base)
    commit(repo, "b.txt", "two\n")  # HEAD is ahead, <src> is not
    cfg = Cfg([REPO])
    assert pp.check_push("git push origin clean:main", str(repo), cfg) is None
    assert pp.check_push("git push origin HEAD:main", str(repo), cfg) is not None


def test_all_refs_flag_is_refused(repo):
    commit(repo, "b.txt", "two\n")
    with pytest.raises(pp.CheckError, match="--all"):
        pp.check_push("git push --all origin", str(repo), Cfg([REPO]))


def test_shell_write_to_approval_state_is_guarded(tmp_path):
    import guard  # noqa: E402 - from hooks/impl, path set at the top
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "orchestra.json").write_text("{}", encoding="utf-8")
    import config  # noqa: E402
    cfg = config.load(proj)
    cmd = "python -c \"open('x/public_review.jsonl','a').write('{}')\""
    assert guard.check(cmd, cfg, None, None)[0] is False


def _git_bash_form(path: Path) -> str:
    """The same folder as Git Bash writes it: C:\\Users\\x -> /c/Users/x."""
    drive, rest = os.path.splitdrive(str(path))
    if not drive:  # POSIX host: the path is already the Git Bash form (no drive to turn into /c/)
        return str(path).replace("\\", "/")
    return "/" + drive.rstrip(":").lower() + rest.replace("\\", "/")


def test_native_path_converts_git_bash_drive_paths_only():
    assert pp._native_path("/c/Users/example/repo") == "C:/Users/example/repo"
    assert pp._native_path("/d") == "D:/"
    assert pp._native_path("C:/Users/example/repo") == "C:/Users/example/repo"
    assert pp._native_path("/usr/share") == "/usr/share"


def test_push_dir_same_folder_for_posix_and_windows_cwd(repo):
    posix = _git_bash_form(repo)
    cmd = "git push origin main"
    assert Path(pp._push_dir(cmd, posix)) == Path(pp._push_dir(cmd, str(repo))) == repo
    # cd and git -C given as Git Bash paths: no doubled drive (c:/c/...)
    assert Path(pp._push_dir(f"cd {posix} && {cmd}", "C:/somewhere")) == repo
    assert Path(pp._push_dir(f"git -C {posix} push origin main", "C:/somewhere")) == repo


def test_check_push_runs_with_git_bash_cwd(repo):
    # Before the fix the POSIX cwd reached `git -C` as c:/c/... and the check raised CheckError (fail-closed).
    commit(repo, "b.txt", "two\n")
    reason = pp.check_push("git push origin main", _git_bash_form(repo), Cfg([REPO]))
    assert reason and "scripts/public_review.sh\" show" in reason


TEXT_ONLY = [
    "echo 'note: the public push guard is on' >> notes.txt",
    'git commit -m "docs: public push guard"',
    'git commit -m "fix: push guard for the owner"',
    "git diff a..fix/x-push-y",
    "sed -i 's/send/push/' notes.md",
    "grep -n 'push' hooks/impl/public_push.py",
]


@pytest.mark.parametrize("cmd", TEXT_ONLY)
def test_text_mentioning_push_is_not_a_push(repo, cmd):
    assert pp.PUSH_RE.search(cmd) is None
    assert pp.check_push(cmd, str(repo), Cfg([REPO])) is None


PUSH_COMMANDS = [
    "git push origin main",
    "git push origin main && echo done",
    "echo ok; git push origin main",
    "true || git push origin main",
    "echo ok | git push origin main",
    "(git push origin main)",
    "git.exe push origin main",
    "git -c user.name=x push origin main",
    'bash -c "git push origin main"',
    "env X=1 git push origin main",
    "time git push origin main",
    "xargs git push origin main",
    "command git push origin main",
    "echo 'git push'",
    'git commit -m "fix: git push guard" && git push origin main',
]


@pytest.mark.parametrize("cmd", PUSH_COMMANDS)
def test_real_push_in_command_position_is_caught(repo, cmd):
    commit(repo, "b.txt", "two\n")
    assert pp.PUSH_RE.search(cmd) is not None
    try:
        reason = pp.check_push(cmd, str(repo), Cfg([REPO]))
    except pp.CheckError:
        reason = "fail-closed"  # a check that cannot run denies the push too
    assert reason


def test_git_dash_C_push_is_caught_from_any_folder(repo, tmp_path):
    commit(repo, "b.txt", "two\n")
    assert pp.PUSH_RE.search(f'git -C "{repo}" push origin main') is not None
    assert pp.check_push(f'git -C "{repo}" push origin main', str(tmp_path), Cfg([REPO])) is not None


def test_cli_refuses_show_without_plugin_data(repo, tmp_path):
    """Without CLAUDE_PLUGIN_DATA the script would write to a folder the hook does not read: it refuses."""
    commit(repo, "b.txt", "two\n")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_DATA"}
    res = subprocess.run([sys.executable, str(IMPL / "public_push.py"), "show", str(repo), "HEAD~1..HEAD"],
                         capture_output=True, text=True, env=env)
    assert res.returncode == 2
    assert "CLAUDE_PLUGIN_DATA is not set" in res.stderr
    assert not (tmp_path / "plugin-data").exists() or not list((tmp_path / "plugin-data").rglob("*.jsonl"))


def test_denial_prints_the_hook_state_folder_prefix(repo, plugin_data, monkeypatch):
    commit(repo, "b.txt", "two\n")
    reason = pp.check_push("git push origin main", str(repo), Cfg([REPO]))
    assert f'CLAUDE_PLUGIN_DATA="{plugin_data}" bash' in reason


def test_approval_from_owner_shell_is_seen_by_the_hook(repo, plugin_data, capsys):
    """show and approve with the same CLAUDE_PLUGIN_DATA write the file the hook reads (state/public_review.jsonl)."""
    commit(repo, "b.txt", "two\n")
    base = pp._rev(str(repo), "origin/main")
    head = pp._rev(str(repo), "HEAD")
    assert pp.show(str(repo), f"{base}..HEAD") == 0
    digest = capsys.readouterr().out.split("SHOW-HASH: ")[1].split()[0]
    assert pp.approve(str(repo), f"{base}..{head}", digest) == 0
    assert (plugin_data / "state" / "public_review.jsonl").is_file()
    assert pp.check_push("git push origin main", str(repo), Cfg([REPO])) is None


def _words(tmp_path, text="quuxmarker\n"):
    words = tmp_path / "words.txt"
    words.write_text("# invented test list\n" + text, encoding="utf-8")
    return str(words)


def test_default_list_checks_the_public_repo_without_project_key(repo, tmp_path, monkeypatch):
    """The 09.12 miss (0.10.31): the project had no public_push.repos, the default was empty, the push passed silently.
    The default now names the plugin's public repository, so the word check runs in any project."""
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "orchestra.json").write_text(
        json.dumps({"public_push": {"private_words_file": _words(tmp_path)}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    import config  # noqa: E402 - from hooks/impl, path set at the top
    cfg = config.load(proj)
    assert REPO in [str(x).lower() for x in cfg.get("public_push.repos")]
    commit(repo, "leak.txt", "path quuxmarker/x\n")
    reason = pp.check_push("git push origin main", str(repo), cfg)
    assert reason and "private word" in reason
    assert "quuxmarker" not in reason


def test_new_branch_does_not_rescan_published_history(repo, tmp_path):
    """A word already in published main must not block a new branch whose own commits are clean."""
    words = _words(tmp_path)
    commit(repo, "old.txt", "quuxmarker in published history\n")
    git(repo, "update-ref", "refs/remotes/origin/main", pp._rev(str(repo), "HEAD"))
    git(repo, "checkout", "-q", "-b", "feature")
    commit(repo, "b.txt", "two\n")
    reason = pp.check_push("git push origin feature", str(repo), Cfg([REPO], words))
    assert reason is not None and "has not approved" in reason  # approval still applies
    assert "private word" not in reason


def test_new_branch_with_word_in_its_own_commit_is_denied(repo, tmp_path):
    words = _words(tmp_path)
    git(repo, "checkout", "-q", "-b", "feature")
    commit(repo, "leak.txt", "path quuxmarker/x\n")
    reason = pp.check_push("git push origin feature", str(repo), Cfg([REPO], words))
    assert reason and "private word" in reason
    assert "quuxmarker" not in reason
