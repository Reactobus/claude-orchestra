# LOCAL-OK: light plugin tests (small temporary git repositories), vm.sh does not sync claude-orchestra
"""guard.py + owner_approval.py: owner-liftable git operations (0.10.34).

Branch deletion (`git branch -D`), `git stash drop stash@{N}` and restoring the working folder (`git checkout .`,
`git restore .`) are lifted by the owner's yes that names the exact object: a branch, a stash ref or the working
folder (in any spelling: long, 8.3 short, case, slashes). The yes is either the owner's own prompt or the newest answer
of an AskUserQuestion dialog after it. One yes lifts one command. A branch fully merged into origin/main is deleted
without any yes. reset --hard, rebase, force push, clean -f, stash clear, checkout --force and history rewrites are
never lifted, even with a yes that names them.
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import config  # noqa: E402
import guard  # noqa: E402
import owner_approval  # noqa: E402

APPROVE_WORDS = ["yes", "approve", "go ahead"]


def _cfg(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    settings = {"guard": {"owner_approval_words": APPROVE_WORDS}}
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    return config.load(proj)


def _stamp(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def _transcript(tmp_path, records):
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    return str(path)


def _owner(text, ago=2):
    return {"type": "user", "timestamp": _stamp(ago), "origin": {"kind": "human"},
            "message": {"role": "user", "content": text}}


def _ask_then_answer(answer_text, question, ago=1):
    """The owner's neutral prompt, the agent's AskUserQuestion, the owner's choice in the dialog."""
    return [
        _owner("check the branches and the stashes", ago=ago + 1),
        {"type": "assistant", "timestamp": _stamp(ago + 1),
         "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "q1",
                                                       "name": "AskUserQuestion", "input": {}}]}},
        {"type": "user", "timestamp": _stamp(ago),
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "q1",
                     "content": f'User has answered your questions: "{question}"="{answer_text}". '
                                "You can now continue."}]}},
    ]


def _pre(cmd, transcript, mode="bypassPermissions"):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, "permission_mode": mode,
            "transcript_path": transcript}


def _check(cfg, tr, cmd, cwd):
    return guard.check(cmd, cfg, cwd, _pre(cmd, tr))[0]


def _repo(tmp_path, name="work"):
    """A repository: main with origin/main pointing at it, `merged-b` inside origin/main, `open-b` with one more
    commit that is not in origin/main, and two stash entries."""
    repo = tmp_path / name
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t.t", *args],
                              capture_output=True, text=True, check=True).stdout

    git("init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-q", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("branch", "merged-b")
    git("checkout", "-q", "-b", "open-b")
    (repo / "b.txt").write_text("2\n", encoding="utf-8")
    git("add", "b.txt")
    git("commit", "-q", "-m", "open work")
    git("checkout", "-q", "main")
    (repo / "a.txt").write_text("stash one\n", encoding="utf-8")
    git("stash", "push", "-q", "-m", "one")
    (repo / "a.txt").write_text("stash two\n", encoding="utf-8")
    git("stash", "push", "-q", "-m", "two")
    return repo


def _tr(tmp_path, answer, question):
    return _transcript(tmp_path, _ask_then_answer(answer, question))


# --- branch deletion ----------------------------------------------------------------------------------------------

def test_unmerged_branch_delete_is_refused_without_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _transcript(tmp_path, [_owner("ok, go on")])
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is False


def test_yes_in_askuserquestion_lifts_branch_delete_of_the_named_branch(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, f"Yes, all", f"Delete branch open-b in {repo} and the stashes?")
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is True


def test_yes_naming_another_branch_does_not_lift(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, f"Yes, all", f"Delete branch other-b in {repo}?")
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is False


def test_negated_answer_does_not_lift(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, f"No, do not delete", f"Delete branch open-b in {repo}?")
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is False


def test_merged_branch_is_deleted_without_any_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _transcript(tmp_path, [_owner("ok")])
    assert _check(cfg, tr, "git branch -D merged-b", str(repo)) is True


def test_yes_by_owner_prompt_lifts_branch_delete(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _transcript(tmp_path, [_owner(f"yes, delete branch open-b in {repo}")])
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is True


def test_one_yes_lifts_one_command(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, f"Yes, all", f"Delete branch open-b in {repo}?")
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is True
    owner_approval.consume(_pre("", tr), cfg)
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is False


def test_marker_is_not_needed(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, f"Yes, all", f"Delete branch open-b in {repo}?")
    assert _check(cfg, tr, "git branch -D open-b", str(repo)) is True


# --- stash drop ---------------------------------------------------------------------------------------------------

def test_stash_drop_needs_yes_naming_the_exact_ref(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    assert _check(cfg, _tr(tmp_path, "Yes, all", f"Drop stash@{{0}} in {repo}?"), "git stash drop stash@{1}", str(repo)) is False
    assert _check(cfg, _tr(tmp_path, "Yes, all", f"Drop stash@{{1}} in {repo}?"), "git stash drop stash@{1}", str(repo)) is True


def test_stash_drop_without_explicit_ref_is_refused(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    assert _check(cfg, _tr(tmp_path, "Yes, all", f"Drop stash@{{0}} in {repo}?"), "git stash drop", str(repo)) is False


def test_stash_clear_is_never_lifted(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", "Clear the stash (git stash clear) and all of it?")
    assert _check(cfg, tr, "git stash clear", str(repo)) is False


# --- restoring the working folder ---------------------------------------------------------------------------------

def test_restore_all_needs_yes_naming_the_working_folder(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {repo}?")
    assert _check(cfg, tr, "git restore .", str(repo)) is True


def test_restore_all_without_named_folder_is_refused(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", "Discard all changes?")
    assert _check(cfg, tr, "git restore .", str(repo)) is False


def test_restore_all_yes_about_another_folder_is_refused(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", "Discard all changes in D:/other/folder?")
    assert _check(cfg, tr, "git restore .", str(repo)) is False


def test_restore_all_matches_folder_in_other_case_and_slashes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    spelled = str(repo).replace("\\", "/").upper()
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {spelled}?")
    assert _check(cfg, tr, "git restore .", str(repo)) is True


def test_restore_all_matches_the_8dot3_short_form_of_the_folder(tmp_path):
    if os.name != "nt":
        return  # 8.3 short names exist on Windows only
    cfg = _cfg(tmp_path)
    repo = _repo(tmp_path, name="a-folder-with-a-long-name")
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    short = str(repo) if not ctypes.windll.kernel32.GetShortPathNameW(str(repo), buf, 32768) else buf.value
    if short.lower() == str(repo).lower():
        return  # 8.3 names are off on this volume: the case and slash test above covers the spelling
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {short}?")
    assert _check(cfg, tr, "git restore .", str(repo)) is True


def test_restore_of_a_pathspec_other_than_dot_is_refused(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {repo}?")
    assert _check(cfg, tr, "git restore :/", str(repo)) is False


# --- never lifted, even with a yes that names them ----------------------------------------------------------------

NEVER = [
    ("git reset --hard", "Reset the repository (git reset --hard)?"),
    ("git rebase main", "Rebase the branch onto main?"),
    ("git clean -f", "Delete untracked files (git clean -f)?"),
    ("git checkout --force", "Discard changes (git checkout --force)?"),
    ("git stash clear", "Clear the stash?"),
    ("git filter-branch --all", "Rewrite the history (filter-branch)?"),
]


def test_hard_git_operations_are_never_lifted_even_with_a_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    for cmd, question in NEVER:
        tr = _tr(tmp_path, "Yes, all", question + " " + cmd)
        assert _check(cfg, tr, cmd, str(repo)) is False, cmd


def test_yes_naming_the_branch_does_not_lift_a_reset_of_it(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Reset branch open-b in {repo} (git reset --hard open-b)?")
    assert _check(cfg, tr, "git reset --hard open-b", str(repo)) is False


# --- the folder of each git stage: -C, cd, pushd, Set-Location; a folder that cannot be told is refused -----------

def test_yes_naming_the_c_target_folder_lifts_restore_there(tmp_path):
    cfg, session, other = _cfg(tmp_path), _repo(tmp_path, "session"), _repo(tmp_path, "other")
    cmd = f'git -C "{other}" restore .'
    assert _check(cfg, _tr(tmp_path, "Yes, all", f"Discard all changes in {other}?"), cmd, str(session)) is True


def test_yes_naming_only_the_session_folder_does_not_lift_restore_in_c_target(tmp_path):
    cfg, session, other = _cfg(tmp_path), _repo(tmp_path, "session"), _repo(tmp_path, "other")
    cmd = f'git -C "{other}" restore .'
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {session}?")
    assert _check(cfg, tr, cmd, str(session)) is False


def test_relative_c_target_is_resolved_from_the_session_folder(tmp_path):
    cfg, session, other = _cfg(tmp_path), _repo(tmp_path, "session"), _repo(tmp_path, "other")
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {other}?")
    assert _check(cfg, tr, "git -C ../other restore .", str(session)) is True


def test_cd_before_the_command_moves_the_folder(tmp_path):
    cfg, session, other = _cfg(tmp_path), _repo(tmp_path, "session"), _repo(tmp_path, "other")
    cmd = f'cd "{other}" && git restore .'
    assert _check(cfg, _tr(tmp_path, "Yes, all", f"Discard all changes in {other}?"), cmd, str(session)) is True
    assert _check(cfg, _tr(tmp_path, "Yes, all", f"Discard all changes in {session}?"), cmd, str(session)) is False


def test_merged_branch_is_checked_in_the_c_target_repository(tmp_path):
    # merged-b is merged in `other`; the session folder is not a repository, so a check there would fail
    cfg, other = _cfg(tmp_path), _repo(tmp_path, "other")
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _check(cfg, _transcript(tmp_path, [_owner("ok")]), f'git -C "{other}" branch -D merged-b', str(plain)) is True


def test_dynamic_c_target_is_refused_even_with_a_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {repo}?")
    assert _check(cfg, tr, 'git -C "$TARGET" restore .', str(repo)) is False


def test_dynamic_cd_is_refused_even_with_a_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {repo}?")
    assert _check(cfg, tr, "cd $HOME_DIR && git restore .", str(repo)) is False


def test_subshell_cd_is_refused_even_with_a_yes(tmp_path):
    cfg, session, other = _cfg(tmp_path), _repo(tmp_path, "session"), _repo(tmp_path, "other")
    tr = _tr(tmp_path, "Yes, all", f"Discard all changes in {other}?")
    assert _check(cfg, tr, f'(cd "{other}") && git restore .', str(session)) is False


# --- compound commands: each git stage is decided, one yes lifts the whole command when it names every object ----

def test_compound_branch_delete_then_reset_hard_is_refused_even_with_a_yes(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Delete branch merged-b and reset the repository in {repo}?")
    assert _check(cfg, tr, "git branch -D merged-b && git reset --hard", str(repo)) is False


def test_two_stash_drops_are_lifted_by_one_yes_naming_both(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Drop stash@{{1}} and stash@{{2}} in {repo}?")
    assert _check(cfg, tr, "git stash drop stash@{1}; git stash drop stash@{2}", str(repo)) is True


def test_two_stash_drops_need_both_refs_named(tmp_path):
    cfg, repo = _cfg(tmp_path), _repo(tmp_path)
    tr = _tr(tmp_path, "Yes, all", f"Drop stash@{{1}} in {repo}?")
    assert _check(cfg, tr, "git stash drop stash@{1}; git stash drop stash@{2}", str(repo)) is False
