#!/usr/bin/env python
"""Command guard (PreToolUse, Bash|PowerShell): shared part of the validator.

Blocks (exit 2, JSON {"decision":"block","reason":...} on stderr):
  1) destructive git: reset --hard, rebase, any --force / -f on push, checkout -f, clean -f, branch -D ...;
  2) recursive deletion (rm -r, Remove-Item -Recurse, rd /s, del /s): only inside the roots of hooks.delete_allow_file
     (absolute paths, no variables);
  3) writing, moving or deleting model files (hooks.model_extensions) outside hooks.model_exempt_dirs, except the exact
     own test files of the registry (`<paths.state_dir>/own-test-files.txt`), and any mask or variable path there;
  4) skipping git hooks (--no-verify, commit -n, core.hooksPath), endless streams, disk and reboot commands,
     deletion by selection, remote commands; see destructive_findings().
Commands are parsed into words by cmdparse.py (quotes removed, wrappers sh -c / cmd /c / powershell -c / eval / ssh
expanded), so the checks see the same words that the shell runs. Parsing is linear in the length of the command.

Input: JSON on stdin, field tool_input.command. Fail-open: any parse error -> allow (exit 0).
  5) writes from shell into tracked git files (guard.shell_repo_writes, off by default): shell_repo_writes.py.
Project rules beyond this (for example, a ban on shell writes into code files) - through keys or in project hooks.
"""
from __future__ import annotations

import json
import os
import posixpath
from collections import Counter
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config  # noqa: E402  (work branch name: a branch merged into it counts as merged, 0.10.66)
import cmdparse  # noqa: E402  (linear tokenizer: words, quotes, wrappers)
import deletion  # noqa: E402  (deletion rules: remote:, masks, own test-file registry)
import shell_repo_writes  # noqa: E402  (shell writes into tracked git files; guard.shell_repo_writes)
import guard_decision  # noqa: E402  (ask / deny output for decisions left to the owner)
import owner_approval  # noqa: E402  (the owner's recent yes in chat: evidence for the marker, 0.10.23)
import agent_registry  # noqa: E402  (files the agent created: a plain rm of them needs no question, 0.10.31)
import artifacts  # noqa: E402  (the agent's test artifacts: a recursive rm of unreferenced ones needs no question, 0.10.42)
import archive_evidence  # noqa: E402  (work saved as a patch in the archive: stash drop and worktree remove need no yes, 0.10.43)

MAX_COMMAND_CHARS = 65536  # a longer command is refused without parsing (the parser is linear; this bounds the work)
# The model does not write the protected settings from shell either (Edit/Write: class_start_guard.py)
PROTECTED_FILE = re.compile(r"orchestra\.json|delete-allow\.txt|own-test-files\.txt|presence\.json|public_review\.jsonl"
                            r"|agent-created\.jsonl|artifacts\.jsonl", re.I)


def norm(p: str) -> str:
    return p.replace("\\", "/").rstrip("/").lower()


def read_lines(path: Path) -> list[str]:
    try:
        return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    except Exception:
        return []


def own_registry_path(cfg) -> Path:
    """hooks.own_test_registry; empty - <paths.state_dir>/own-test-files.txt."""
    if str(cfg.get("hooks.own_test_registry")).strip():
        return cfg.path("hooks.own_test_registry")
    return cfg.path("paths.state_dir") / "own-test-files.txt"


def block(reason: str) -> tuple[bool, str]:
    return False, reason


def _lng(tok: str, full: str, minlen: int) -> bool:
    """tok is a long option `full` or its unambiguous abbreviation of at least minlen characters (git accepts those)."""
    key = tok.split("=", 1)[0]
    return key.startswith("--") and len(key) >= minlen and (full.startswith(key) or key.startswith(full))


def _short(tok: str, letters: str) -> bool:
    """tok is a short option cluster (-f, -fdx, -uf) containing one of the letters."""
    return tok.startswith("-") and not tok.startswith("--") and any(ch in letters for ch in tok[1:].split("=", 1)[0])


# --- git
GIT_GLOBAL_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                  "--super-prefix"}
HOOK_SKIP_SUBS = {"commit", "merge", "push", "am", "cherry-pick", "revert", "rebase"}
SHORT_WITH_VALUE = set("mFCcuSt")  # commit options that take a value: the rest of the cluster is that value
MSG_OPTS = {"-m", "-F", "--message", "--file", "-t", "--template"}
REMOTE_DELETE_TEXT = "git push --delete (deleting a branch on the remote repository)"


def _git_parts(args: list) -> tuple[str, list, list[str]]:
    """(subcommand, words after it, -c settings) of a git invocation (args - the words after `git`)."""
    i, configs = 0, []
    while i < len(args) and args[i][0].startswith("-"):
        t = args[i][0]
        if t in GIT_GLOBAL_ARG and i + 1 < len(args):
            if t == "-c":
                configs.append(args[i + 1][0])
            i += 2
        else:
            i += 1
    if i >= len(args):
        return "", [], configs
    return args[i][0], args[i + 1:], configs


# --- clean.requireForce (0.10.51): `git clean` without -f refuses only while the setting is on (the default).
# Switching it off in the same command (-c, --config-env, GIT_CONFIG_*) or in the config (git config) removes the guard.
FALSE_WORDS = {"", "false", "no", "off", "0"}  # git reads these as boolean false
CONFIG_VALUE_OPTS = {"-f", "--file", "--blob", "--type", "--default", "--comment"}
CLEAN_OFF_CONFIG = ("git config clean.requireForce set to false (this switches off the -f guard of git clean: every "
                    "git clean would delete without -f)")
CLEAN_OFF_RUN = ("git clean without -f while clean.requireForce is off (-c, --config-env or GIT_CONFIG_* in this command): "
                 "untracked and ignored files are deleted without the -f guard. The dry run (-n) is allowed")
ENV_KEY = re.compile(r"\bGIT_CONFIG_KEY_(\d+)\s*=\s*['\"]?([^\s'\";&|]+)", re.I)
ENV_VALUE = re.compile(r"\bGIT_CONFIG_VALUE_(\d+)\s*=\s*(['\"]?)([^\s'\";&|]*)\2", re.I)
ENV_PARAMS = re.compile(r"\bGIT_CONFIG_PARAMETERS\b[^\n]*?'clean\.requireforce'\s*=\s*'(?:false|no|off|0|)'", re.I)


def _config_off(setting: str) -> bool:
    """A `key=value` setting (git -c) that switches clean.requireForce off. `key` alone means true: not off."""
    key, sep, value = setting.partition("=")
    return bool(sep) and key.lower() == "clean.requireforce" and value.strip().lower() in FALSE_WORDS


def _clean_off_by_config(args: list, configs: list[str]) -> bool:
    """-c clean.requireForce=<false>, or --config-env=clean.requireForce=<VAR> (the value comes from a variable: refused)."""
    words = [w[0] for w in args]
    for i, t in enumerate(words):
        if t.startswith("--config-env"):  # `--config-env=KEY=VAR` or `--config-env KEY=VAR`
            value = t.split("=", 1)[1] if "=" in t else (words[i + 1] if i + 1 < len(words) else "")
            if "clean.requireforce" in value.lower():
                return True
    return any(_config_off(c) for c in configs)


def clean_env_off(cmd: str) -> bool:
    """A GIT_CONFIG_KEY_n=clean.requireForce with VALUE_n false-like, or GIT_CONFIG_PARAMETERS setting it false."""
    keys = {n: k for n, k in ENV_KEY.findall(cmd)}
    values = {n: v for n, _q, v in ENV_VALUE.findall(cmd)}
    if any(k.lower() == "clean.requireforce" and values.get(n, "").lower() in FALSE_WORDS for n, k in keys.items()):
        return True
    return bool(ENV_PARAMS.search(cmd))


def _clean_config_write(sargs: list) -> bool:
    """`git config [scope] clean.requireForce <false-like>`: a write (two positional words), not a read or --unset."""
    positional, skip = [], False
    for w in sargs:
        if skip:
            skip = False
            continue
        if w[0] in CONFIG_VALUE_OPTS:
            skip = True
            continue
        if not w[0].startswith("-"):
            positional.append(w[0])
    return len(positional) >= 2 and positional[0].lower() == "clean.requireforce" and \
        positional[1].strip().lower() in FALSE_WORDS


def git_findings(args: list, allow_remote_delete: bool = False, clean_off: bool = False) -> list[str]:
    """clean_off: the command sets clean.requireForce off in the environment (clean_env_off), see the clean branch."""
    sub, sargs, configs = _git_parts(args)
    found: list[str] = []
    for c in configs:  # an alias runs its value as a git command: check the value too
        key, _, value = c.partition("=")
        if key.lower().startswith("alias."):
            found += [f"alias {key[6:]} -> " + x for x in destructive_findings("git " + value, allow_remote_delete)]
    flags = []
    for w in sargs:
        if w[0] == "--":
            break
        flags.append(w[0])
    paths = [w[0] for w in sargs]
    force = any(_short(f, "f") or _lng(f, "--force", 5) for f in flags)
    dry_run = any(_short(f, "n") or _lng(f, "--dry-run", 5) for f in flags)
    if sub == "reset" and any(_lng(f, "--hard", 4) or _lng(f, "--merge", 4) or _lng(f, "--keep", 4) for f in flags):
        found.append("git reset --hard (or --merge / --keep)")
    elif sub == "rebase" and not any(_lng(f, "--" + w, 4) for f in flags for w in ("abort", "continue", "skip", "quit")):
        found.append("git rebase")
    elif sub == "push":
        if any(_lng(f, "--force", 5) or _lng(f, "--mirror", 6) or _short(f, "f") for f in flags) or \
                any(p.startswith("+") for p in paths):
            found.append("git push that overwrites a branch (--force / -f / +refspec / --mirror)")
        if any(_lng(f, "--delete", 5) or _short(f, "d") for f in flags) or any(p.startswith(":") and len(p) > 1
                                                                                for p in paths):
            if not allow_remote_delete:
                found.append(REMOTE_DELETE_TEXT)
    elif sub == "clean" and force:
        found.append("git clean -f")
    elif sub == "clean" and not dry_run and (clean_off or _clean_off_by_config(args, configs)):
        found.append(CLEAN_OFF_RUN)
    elif sub == "config" and _clean_config_write(sargs):
        found.append(CLEAN_OFF_CONFIG)
    elif sub in ("checkout", "restore", "switch"):
        if sub != "restore" and force:
            found.append(f"git {sub} --force (discards local changes)")
        # restore --staged only changes the index: it does not revert the work tree
        staged_only = (sub == "restore" and any(_lng(f, "--staged", 3) or _short(f, "S") for f in flags)
                       and not any(_lng(f, "--worktree", 3) or _short(f, "W") for f in flags))
        if not staged_only and sub != "switch" and any(p in (".", "./", ":", ":/", "*") or p.startswith(":/") for p in paths):
            found.append(GIT_REVERT)
    elif sub == "branch":
        if any(_short(f, "D") for f in flags) or (force and any(_short(f, "d") or _lng(f, "--delete", 5)
                                                               for f in flags)):
            found.append("git branch -D")
    elif sub == "stash" and sargs and sargs[0][0] in ("drop", "clear"):
        found.append("git stash drop/clear")
    elif sub == "worktree" and sargs and sargs[0][0] == "remove":
        # 0.10.53 (task 676): a plain remove is a finding too - a live copy is refused with or without --force
        found.append("git worktree remove --force" if force else "git worktree remove")
    elif sub in ("filter-branch", "filter-repo"):
        found.append("git history rewrite")
    return found


# --- owner-liftable git operations (0.10.34): the owner's yes names the exact object
STASH_REF = re.compile(r"^stash@\{\d+\}$")
RESTORE_ALL = (".", "./", "--")
GIT_REVERT = "revert of all uncommitted changes"  # git_findings text for checkout/restore of `.`


MAIN_REF = "origin/main"  # 0.10.66: the default merged-into ref; the work branch is the second one (config.merge_bases)
MAIN_REFS = ("origin/main",)


def _journal_in_main(branch: str, base: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """0.10.59 (task 676): the branch has no code change, only journal changes (Tasks/, output/). Such a branch is
    merged only when origin/main holds each of those files in the same form (same content, or absent when the branch
    deleted it). Otherwise the branch's work is not in main: False. No change at all - True. Any git error - False."""
    names = subprocess.run(["git", "-C", cwd, "diff", "-z", "--name-only", "--no-renames", base, branch, "--",
                            "Tasks", "output"], capture_output=True, timeout=10)
    if names.returncode != 0:
        return False
    try:
        files = [f.decode("utf-8") for f in names.stdout.split(b"\0") if f]
    except UnicodeDecodeError:
        return False
    if not files:
        return True
    same = subprocess.run(["git", "-C", cwd, "--literal-pathspecs", "diff", "--quiet", branch, ref, "--", *files],
                          capture_output=True, timeout=10)
    return same.returncode == 0


def _squash_merged(branch: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """True when the branch's changes are in origin/main as content (a squash merge): for each file the branch changed
    against its merge-base with origin/main, the file in origin/main equals the file at the branch's end (a file the
    branch deleted must be absent there too). No changed files - True. Any error - False (fail closed)."""
    base = subprocess.run(["git", "-C", cwd, "merge-base", branch, ref],
                          capture_output=True, text=True, timeout=10)
    if base.returncode != 0 or not base.stdout.strip():
        return False
    # -z: names come raw (no C-quoting); --no-renames: a renamed-away file is listed too; literal pathspecs: no globs
    names = subprocess.run(["git", "-C", cwd, "diff", "-z", "--name-only", "--no-renames", base.stdout.strip(), branch,
                            *CODE_PATHS], capture_output=True, timeout=10)
    if names.returncode != 0:
        return False
    try:
        files = [f.decode("utf-8") for f in names.stdout.split(b"\0") if f]
    except UnicodeDecodeError:
        return False
    if not files:
        return _journal_in_main(branch, base.stdout.strip(), cwd, ref)
    same = subprocess.run(["git", "-C", cwd, "--literal-pathspecs", "diff", "--quiet", branch, ref, "--", *files],
                          capture_output=True, timeout=10)
    return same.returncode == 0


PATCH_LOG_LIMIT = "300"  # commits of origin/main (since the merge-base) that are read for a patch-id match
# 0.10.59 (task 676): the squash check compares code only. A checklist or a journal of the agent's task (Tasks/,
# output/) is never merged into main, so a branch that holds one still counts as squash-merged.
CODE_PATHS = ["--", ".", ":(exclude)Tasks", ":(exclude)output"]


def _patch_ids(data: bytes, cwd: str) -> list[str] | None:
    """`git patch-id --stable` over a patch stream; the output lines are `<patch-id> <commit-or-empty>`."""
    done = subprocess.run(["git", "-C", cwd, "patch-id", "--stable"], input=data,
                          capture_output=True, timeout=20)
    if done.returncode != 0:
        return None
    return [line.split()[0] for line in done.stdout.decode("utf-8", "replace").splitlines() if line.strip()]


def _squash_patch_merged(branch: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """True when one commit of origin/main carries the branch's whole change as the same patch (its patch-id equals the
    patch-id of `git diff <merge-base> <branch>`). It works after main moved on: the squash commit keeps its patch
    even when later commits changed the same files. Only the commits since the merge-base are read (the newest
    PATCH_LOG_LIMIT). Empty branch diff, no merge-base, or any git error - False (fail closed)."""
    base = subprocess.run(["git", "-C", cwd, "merge-base", branch, ref],
                          capture_output=True, text=True, timeout=10)
    if base.returncode != 0 or not base.stdout.strip():
        return False
    start = base.stdout.strip()
    diff = subprocess.run(["git", "-C", cwd, "diff", "--no-renames", "--no-color", "--no-ext-diff", start, branch,
                           *CODE_PATHS], capture_output=True, timeout=20)
    if diff.returncode != 0 or not diff.stdout:
        return False
    mine = _patch_ids(diff.stdout, cwd)
    if not mine or len(mine) != 1:
        return False
    log = subprocess.run(["git", "-C", cwd, "log", "-p", "--no-merges", "--no-color", "--no-ext-diff",
                          "-n", PATCH_LOG_LIMIT, ref, f"^{start}", *CODE_PATHS],
                         capture_output=True, timeout=20)
    if log.returncode != 0:
        return False
    theirs = _patch_ids(log.stdout, cwd) or []
    return mine[0] in theirs


def _all_cherry_in_origin(branch: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """`git cherry origin/main <branch>`: at least one commit, and every line marked `-` (each commit's patch is in
    origin/main already). A `+` line - that commit is not there."""
    done = subprocess.run(["git", "-C", cwd, "cherry", ref, branch], capture_output=True, text=True, timeout=10)
    if done.returncode != 0:
        return False
    marks = [line.split()[0] for line in done.stdout.splitlines() if line.strip()]
    return bool(marks) and all(mark == "-" for mark in marks)


def _task_number(branch: str) -> str | None:
    """The task number of a branch name: the first run of 2-4 digits (`perf/706-ch3a` -> 706). None without one."""
    found = re.search(r"(?<!\d)(\d{2,4})(?!\d)", branch)
    return found.group(1) if found else None


def _task_in_main_since(branch: str, base: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """0.10.52: the branch's task number is in a commit message of origin/main made after the merge-base (the squash
    commit names its task: `(706 ch3a, 0.325.6)`). No number in the branch name - False."""
    number = _task_number(branch)
    if not number:
        return False
    log = subprocess.run(["git", "-C", cwd, "log", "--format=%B%x00", "-n", PATCH_LOG_LIMIT, ref, f"^{base}"],
                         capture_output=True, timeout=20)
    if log.returncode != 0:
        return False
    pattern = re.compile(r"(?<!\d)" + number + r"(?!\d)")
    return any(pattern.search(msg) for msg in log.stdout.decode("utf-8").split("\0"))


def _file_lines(cwd: str, rev: str, path: str) -> list[str] | None:
    """Lines of `path` at `rev`; None - the file is not there. Undecodable text raises (the caller fails closed)."""
    done = subprocess.run(["git", "-C", cwd, "show", f"{rev}:{path}"], capture_output=True, timeout=20)
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8").split("\n")


def _content_in_main(branch: str, base: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """0.10.52: every change of the branch (against its merge-base) is in origin/main as content, although the main
    file may hold more (a squash merge with other work, a version bump, CHANGELOG). Per file: each added line occurs in
    origin/main at least as often as the branch adds it; each removed line occurs there no more than the base keeps it
    after the branch's removals. A file the branch deleted must hold none of its base lines; a file only the branch has
    is not in main - False. Binary change - False."""
    names = subprocess.run(["git", "-C", cwd, "diff", "-z", "--name-only", "--no-renames", base, branch, *CODE_PATHS],
                           capture_output=True, timeout=10)
    if names.returncode != 0:
        return False
    files = [f.decode("utf-8") for f in names.stdout.split(b"\0") if f]
    if not files:
        return _journal_in_main(branch, base, cwd, ref)
    for path in files:
        diff = subprocess.run(["git", "-C", cwd, "--literal-pathspecs", "diff", "-U0", "--no-color", "--no-ext-diff",
                               "--no-renames", base, branch, "--", path], capture_output=True, timeout=20)
        if diff.returncode != 0 or b"Binary files" in diff.stdout or b"GIT binary patch" in diff.stdout:
            return False
        added: list[str] = []
        removed: list[str] = []
        in_hunk = False
        for line in diff.stdout.decode("utf-8").split("\n"):
            if line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line.startswith("+"):
                added.append(line[1:])
            elif in_hunk and line.startswith("-"):
                removed.append(line[1:])
        main_lines = _file_lines(cwd, ref, path)
        if main_lines is None:
            if _file_lines(cwd, branch, path) is not None:
                return False  # the branch has the file, origin/main does not
            main_lines = []
        base_lines = _file_lines(cwd, base, path) or []
        in_main, in_base = Counter(main_lines), Counter(base_lines)
        add, rem = Counter(added), Counter(removed)
        if any(in_main[line] < count for line, count in add.items()):
            return False
        if any(in_main[line] > in_base[line] - count + add[line] for line, count in rem.items()):
            return False
    return True


def _merged_into_origin(branch: str, cwd: str, refs: tuple[str, ...] = MAIN_REFS) -> bool:
    """True when the branch is in one of the refs (origin/main, and the project's work branch, 0.10.66): it is an
    ancestor, or every commit of it is there as the same patch (git cherry), or its changes are there as content (a
    squash merge, see _squash_merged), or one commit of the ref has the same patch (_squash_patch_merged, 0.10.48).
    Any git error - False (the branch is not known to be merged, so the owner's yes is needed). The commit message is
    not read: a task number in it proves nothing."""
    if not branch or branch.startswith("-"):
        return False
    try:
        return any(_merged_into_ref(branch, cwd, ref) for ref in refs)
    except Exception:
        return False


def _merged_into_ref(branch: str, cwd: str, ref: str) -> bool:
    """0.10.66: the checks of _merged_into_origin against one ref."""
    if subprocess.run(["git", "-C", cwd, "merge-base", "--is-ancestor", branch, ref],
                      capture_output=True, timeout=10).returncode == 0:
        return True
    if _all_cherry_in_origin(branch, cwd, ref):
        return True
    if _squash_merged(branch, cwd, ref):
        return True
    if _squash_patch_merged(branch, cwd, ref):
        return True
    return _task_and_content_in_main(branch, cwd, ref)


def _task_and_content_in_main(branch: str, cwd: str, ref: str = MAIN_REF) -> bool:
    """0.10.52 (task 676): a squash-merged branch whose squash commit has other work too (the patch-id differs): the
    task number is in origin/main's log after the merge-base AND every change of the branch is in origin/main."""
    base = subprocess.run(["git", "-C", cwd, "merge-base", branch, ref], capture_output=True, text=True, timeout=10)
    if base.returncode != 0 or not base.stdout.strip():
        return False
    start = base.stdout.strip()
    return _task_in_main_since(branch, start, cwd, ref) and _content_in_main(branch, start, cwd, ref)


CD_NAMES = {"cd", "chdir", "pushd", "set-location", "sl", "push-location"}
POP_NAMES = {"popd", "pop-location"}
DYNAMIC_TARGET = re.compile(r"[$`%~*?]")


def _resolve_folder(base, target):
    """Folder a relative or absolute target names, seen from `base`; None when unknown (no base, a variable, a
    substitution, `cd -`). Git Bash `/c/...` is read as `C:/...`."""
    if base is None or target is None or not target or target == "-" or DYNAMIC_TARGET.search(target):
        return None
    m = re.match(r"^/([A-Za-z])/(.*)$", target)
    if m:
        target = m.group(1).upper() + ":/" + m.group(2)
    if re.match(r"^(?:[A-Za-z]:|/|\\\\)", target):
        return os.path.normpath(target)
    return os.path.normpath(os.path.join(base, target))


def _git_folder(args, base):
    """The folder a git command runs in: the folder before it, moved by each `-C <dir>` (git applies them in turn).
    None when a `-C` target is unknown."""
    cur, i = base, 0
    while i < len(args) and args[i][0].startswith("-"):
        if args[i][0] == "-C":
            if i + 1 >= len(args) or args[i + 1][1]:
                return None
            cur = _resolve_folder(cur, args[i + 1][0])
            i += 2
        else:
            i += 2 if args[i][0] in GIT_GLOBAL_ARG else 1
    return cur


LIVE_FILE_CAP = 20000  # 0.10.53 (task 676): tracked and untracked (not ignored) files listed in one copy; more - refused
GIT_LIVE_TIMEOUT = 30  # seconds per git call of the liveness check; a timeout is an error (fail closed)


def _git_out(folder: str, *args: str) -> bytes | None:
    """stdout of `git -C folder <args>` as bytes; None on any error (fail closed for the caller)."""
    try:
        done = subprocess.run(["git", "-C", folder, *args], capture_output=True, timeout=GIT_LIVE_TIMEOUT)
    except Exception:
        return None
    return done.stdout if done.returncode == 0 else None


def _main_head(folder: str) -> str | None:
    """HEAD of the main working copy (the first entry of `git worktree list`); None on any error."""
    listing = _git_out(folder, "worktree", "list", "--porcelain")
    if not listing:
        return None
    first = listing.decode("utf-8", "replace").splitlines()[0]
    if not first.startswith("worktree "):
        return None
    head = _git_out(first[len("worktree "):], "rev-parse", "--verify", "-q", "HEAD^{commit}")
    return head.decode("ascii", "replace").strip() if head else None


def _nothing_to_lose(folder: str, refs: tuple[str, ...] = MAIN_REFS) -> bool | None:
    """0.10.53: True when the copy holds nothing that a remove would lose: no change against HEAD, no untracked
    (not ignored) file, and HEAD is an ancestor of one of the refs (origin/main, the work branch: 0.10.66; the main
    working copy's HEAD when there is no origin/main). False - something to lose. None - unknown (a git error)."""
    try:
        diff = subprocess.run(["git", "-C", folder, "diff", "HEAD", "--quiet", *CODE_PATHS], capture_output=True,
                              timeout=GIT_LIVE_TIMEOUT)
    except Exception:
        return None
    if diff.returncode == 1:
        return False
    if diff.returncode != 0:
        return None
    # 0.10.59 (task 676): the agent's journal (Tasks/, output/) is not code: its changes are not work to lose
    untracked = _git_out(folder, "ls-files", "-z", "-o", "--exclude-standard", *CODE_PATHS)
    if untracked is None:
        return None
    if untracked:
        return False
    present = [r for r in refs if _git_out(folder, "rev-parse", "--verify", "-q", f"{r}^{{commit}}") is not None]
    if not present:
        head = _main_head(folder)
        if head is None:
            return None
        present = [head]
    for ref in present:
        try:
            ancestor = subprocess.run(["git", "-C", folder, "merge-base", "--is-ancestor", "HEAD", ref],
                                      capture_output=True, timeout=GIT_LIVE_TIMEOUT)
        except Exception:
            return None
        if ancestor.returncode == 0:
            return True
        if ancestor.returncode != 1:
            return None
    # 0.10.59 (task 676): a squash-merged branch is not an ancestor of origin/main, but its copy holds nothing new
    branch = _git_out(folder, "symbolic-ref", "-q", "--short", "HEAD")
    if not branch or not branch.strip():
        return False  # detached and not an ancestor: the commits are not in main
    return _merged_into_origin(branch.decode("utf-8", "replace").strip(), folder, refs)


def worktree_live(folder: str, minutes: float, now: float | None = None,
                  refs: tuple[str, ...] = MAIN_REFS) -> str | None:
    """0.10.53 (task 676): None when a remove of the copy is allowed without a yes; otherwise the refusal text.
    Nothing to lose (see _nothing_to_lose) - None. Otherwise the copy is live when a file of its tracked or untracked
    (not ignored) files, as `git ls-files -c -o --exclude-standard` lists them, changed no earlier than `minutes` ago.
    Ignored folders (.venv, build caches, output/) are not read. Any git error, unreadable file, or more than
    LIVE_FILE_CAP listed files - refused (fail closed)."""
    now = time.time() if now is None else now
    limit = now - float(minutes) * 60
    if not os.path.isdir(folder):
        return f"the copy {folder} cannot be read (not a folder): refused"
    nothing = _nothing_to_lose(folder, refs)
    if nothing is None:
        return f"the copy {folder} cannot be checked (git error): refused"
    if nothing:
        return None
    listed = _git_out(folder, "ls-files", "-z", "-c", "-o", "--exclude-standard")
    if listed is None:
        return f"the copy {folder} cannot be read (git ls-files failed): refused"
    names = [n for n in os.fsdecode(listed).split("\0") if n]
    if len(names) > LIVE_FILE_CAP:
        return (f"the copy {folder} lists more than {LIVE_FILE_CAP} files: not checked, refused "
                "(wait for the end of the agent's work, or the owner's yes naming this folder)")
    for rel in names:
        try:
            mtime = os.stat(os.path.join(folder, rel)).st_mtime
        except FileNotFoundError:
            continue  # a deleted file is not a sign of work going on; the archive patch covers its change
        except OSError as exc:
            return f"the copy {folder} cannot be read ({exc}): refused"
        if mtime >= limit:
            ago = max(0, int((now - mtime) // 60))
            return (f"the copy {folder} is live: {rel} was changed {ago} min ago (refused if changed within "
                    f"{minutes} min). Wait for the end of the work in this copy, or ask the owner for a yes "
                    "that names this folder")
    return None


WORKTREE_MODEL_EXT = ("stl", "obj", "3mf", "step", "stp", "lys", "lyt", "lymesh", "chitubox", "ctb", "fbx", "usdz",
                      "usda", "usdc")


def _worktree_list(folder: str) -> list[str]:
    """Paths of `git worktree list` of the folder, the main working copy first; [] on any error."""
    listing = _git_out(folder, "worktree", "list", "--porcelain")
    if not listing:
        return []
    return [line[len("worktree "):].strip() for line in listing.decode("utf-8", "replace").splitlines()
            if line.startswith("worktree ")]


def _model_file_under(target: str, exts: list[str]) -> bool | None:
    """True - a file with a model extension is at or under target; False - none; None - not readable (fail closed)."""
    pattern = re.compile(r"\.(?:" + "|".join(re.escape(e) for e in exts) + r")$", re.I)
    if os.path.isfile(target):
        return bool(pattern.search(target))
    errors: list[OSError] = []
    for _dirpath, _dirs, names in os.walk(target, onerror=errors.append):
        if any(pattern.search(name) for name in names):
            return True
    return None if errors else False


def worktree_inner_allowed(cmd: str, cwd: str, cfg) -> bool:
    """0.10.64 (task 676): a recursive delete of a folder INSIDE a linked working copy (`git worktree list` of cwd).
    Allowed without a yes when: the target is strictly inside a linked copy (not the main copy, not the copy folder
    itself, no `..`, no variables - deletion.recursive_allowed), no file with a model extension is at or under it, and
    the copy is not live (worktree_live, guard.live_copy_minutes: the in-use check). Any error - False (the block stays)."""
    try:
        copies = _worktree_list(cwd)
        if len(copies) < 2:
            return False
        linked = [c.replace("\\", "/").rstrip("/") for c in copies[1:]]  # copies[0] is the main working copy
        if not deletion.recursive_allowed(cmd, [c + "/" for c in linked]):
            return False
        exts = list(WORKTREE_MODEL_EXT) + [str(e).strip().lstrip(".") for e in (cfg.get("hooks.model_extensions") or [])]
        for match in deletion.PATH_RE.finditer(cmd):
            path = next(p for p in match.groups() if p)
            norm = deletion.GITBASH_RE.sub(lambda m: m.group(1) + ":/", path.replace("\\", "/"))
            copy = next((c for c in linked if norm.lower().startswith(c.lower() + "/")), None)
            refs = config.merge_bases(cfg)  # 0.10.66: origin/main and the work branch
            if copy is None or worktree_live(copy, cfg.get("guard.live_copy_minutes"), refs=refs) is not None:
                return False
            if _model_file_under(norm, exts) is not False:
                return False
        return True
    except Exception:
        return False


def git_lift(pipes, cwd: str, raw_cmd: str = "", cfg=None, reasons: list[str] | None = None) -> list[str] | None:
    """The objects the owner's yes must name for the git operations of this command. Each git stage runs in its own
    folder (the folder of the session, moved by `cd`/`pushd`/`Set-Location` before it in this command, and by `-C`).
    The names are the object and that folder: [branch, folder], [stash@{N}, folder], [folder]. [] - only branches
    merged into origin/main or the work branch (0.10.66) are deleted (no yes needed). None - never lifted: reset --hard, rebase, force push,
    clean -f, stash clear, filter-branch, an alias, `restore :/` or a pathspec other than `.`, `checkout --force`,
    a stash drop without an exact stash@{N}, a folder that cannot be told (variable, substitution, subshell), or any
    git operation this function does not know. A stash drop and a `worktree remove --force` need no yes when the
    work is saved in the archive as the same patch (archive_evidence.py, cfg needed); without it they name the object."""
    names: list[str] = []
    refs = config.merge_bases(cfg) if cfg is not None else MAIN_REFS  # 0.10.66: origin/main and the work branch
    folder: str | None = cwd
    in_subshell = "(" in raw_cmd or ")" in raw_cmd  # `(cd x) && git ...`: the cd is not kept after the subshell
    for pipe in pipes:
        for stage in pipe:
            name, args, _dyn = cmdparse.head_args(stage)
            if name in CD_NAMES:
                targets = [w for w in args if not w[0].startswith("-")]
                if len(pipe) > 1 or in_subshell or not targets or targets[0][1]:
                    folder = None
                else:
                    folder = _resolve_folder(folder, targets[0][0])
                continue
            if name in POP_NAMES:
                folder = None
                continue
            if name != "git":
                continue
            # 0.10.63 (task 676): redirection targets (`2>&1 | tail`, `> log`) are not git arguments
            args = [w for w in args if not w[2]]
            found = git_findings(args, clean_off=clean_env_off(raw_cmd))
            if not found:
                continue
            sub, sargs, configs = _git_parts(args)
            words = [w[0] for w in sargs]
            here = _git_folder(args, folder)
            if len(found) != 1 or configs or here is None:
                return None
            kind = found[0]
            if kind == "git branch -D":
                branches = [w for w in words if not w.startswith("-")]
                if not branches:
                    return None
                for b in branches:
                    if _merged_into_origin(b, here, refs):
                        continue
                    if cfg is not None and archive_evidence.branch_archived(cfg, here, b, refs):
                        continue  # the whole change is saved in the archive as the same patch
                    if cfg is not None and archive_evidence.branch_bundled(cfg, here, b):
                        continue  # 0.10.48: the archive holds a verified git bundle at the branch's current tip
                    names += [b, here]
            elif kind == "git stash drop/clear":
                if sub != "stash" or len(words) != 2 or words[0] != "drop" or not STASH_REF.match(words[1]):
                    return None
                if cfg is None or not archive_evidence.stash_archived(cfg, here, words[1]):
                    names += [words[1], here]
            elif kind == GIT_REVERT:
                if sub not in ("checkout", "restore") or not all(w in RESTORE_ALL or w.startswith("-") for w in words):
                    return None
                names.append(here)
            elif kind.startswith("git worktree remove"):
                targets = [w for w in words[1:] if not w.startswith("-")]
                if len(targets) != 1 or targets[0][:1] in ("$", "`", "%", "~"):
                    return None
                target = _resolve_folder(here, targets[0])
                if target is None:
                    return None
                # 0.10.53 (task 676): a live copy needs the owner's yes naming the folder; the archive does not lift it
                minutes = cfg.get("guard.live_copy_minutes") if cfg is not None else 30
                why = worktree_live(target, minutes, refs=refs)
                if why is not None:
                    if reasons is not None:
                        reasons.append(why)
                    names.append(target)
                elif kind == "git worktree remove --force" and (
                        cfg is None or not archive_evidence.worktree_archived(cfg, target)):
                    names.append(target)
            else:
                return None
    return names


# --- non-git destructive commands
LOOKUP_NAMES = {"grep", "egrep", "rg", "findstr", "select-string", "sls", "echo", "printf", "write-host",
                "write-output", "cat", "type", "less", "head", "tail", "man", "which", "get-help", "get-command"}
DISK_HOST = re.compile(r"\b(?:Format-Volume|Clear-Disk|diskpart|mkfs(?:\.\w+)?|Restart-Computer|Stop-Computer)\b|"
                       r"\bshutdown(?:\.exe)?\s+[-/][rshHpP]\b|\bof=/dev/(?:sd|nvme|hd|xvd|mmcblk|r?disk)|"
                       + re.escape(r"\\.\PhysicalDrive"), re.I)
DEV_TARGET = re.compile(r"^(?:/dev/(?:sd|nvme|hd|xvd|mmcblk|r?disk)|" + re.escape(r"\\.\PhysicalDrive") + ")", re.I)
REMOTE_CALL = re.compile(r"(?<![\w./~-])ssh(?:\.exe)?\s+\S|\b(?:Invoke-Command|Enter-PSSession)\b", re.I)
# the ssh call and its arguments: up to the next separator outside quotes (`ssh h uptime; pkill x` runs pkill here)
REMOTE_SEG = re.compile(r"(?<![\w./~-])ssh(?:\.exe)?\s+(?:\"[^\"\n]*\"|'[^'\n]*'|[^;&|\n\"'])*", re.I)
SHELL_NAME = re.compile(r"powershell(?:\.exe)?|pwsh|bash|sh|cmd|wsl|ssh", re.I)
REMOTE_VERBS = [
    re.compile(r"\bsystemctl\s+(?:--user\s+)?(?:restart|stop|disable|mask|kill|reboot|poweroff)\b"),
    re.compile(r"\bservice\s+\S+\s+(?:restart|stop)\b"),
    re.compile(r"\bdocker\s+(?:restart|stop|kill|rm|rmi)\b|"
               r"\bdocker(?:\s+compose|-compose)\b[^|;&\n]*?\s(?:restart|stop|kill|rm|down)\b"),
    re.compile(r"\bdocker\s+(?:system|volume|image|container|network)\s+(?:prune|rm)\b"),
    re.compile(r"(?:^|[;&'\"]|\bsudo(?:\s+-\w+)*)\s*(?:reboot|poweroff|halt|shutdown)(?![\w|)-])"),
    re.compile(r"(?<![\w-])(?:pkill|killall)(?![\w-])|\bkill\s+-(?:9|KILL)\b"),
    re.compile(r"\bufw\s+(?:deny|reject|enable|disable|delete|reset|limit)\b|\biptables\s+-[ADIFX]\b|"
               r"\bnft\s+(?:add|delete|flush|insert)\b"),
    re.compile(r"\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA|INDEX)|TRUNCATE|DELETE\s+FROM)\b", re.I),
    re.compile(r"\bpatronictl\b.*?\b(?:restart|reload|failover|switchover|reinit|remove|pause)\b|"
               r"\bpg_ctl(?:cluster)?\b.*?\b(?:stop|restart)\b"),
]
# task 934: `bash <script>.sh "text"` runs a script, its quoted arguments are data. Only this form is not a wrapper:
# bash or sh, no option before the script except -n -x -e -u, the script name ends with .sh, no `--` among its
# arguments, and not lockq.sh nor vm.sh / tjs.sh run (those run their argument as a command).
SCRIPT_RUN_OPTION = re.compile(r"^-[nxeu]+$")


def _script_run(name: str, args: list) -> bool:
    if name not in ("bash", "sh"):
        return False
    texts = [w[0] for w in args]
    i = 0
    while i < len(texts) and texts[i].startswith("-"):
        if not SCRIPT_RUN_OPTION.match(texts[i]):
            return False
        i += 1
    if i >= len(texts) or not texts[i].lower().endswith(".sh") or "--" in texts[i:]:
        return False
    base = re.split(r"[\\/]", texts[i])[-1].lower()
    if base == "lockq.sh":
        return False
    return not (base in ("vm.sh", "tjs.sh") and texts[i + 1:i + 2] == ["run"])


# deletion by selection: nobody saw the file names
PIPED_DELETE = re.compile(r"\|\s*(?:Remove-Item|ri|rm|del)(?=[\s\"')|;&]|$)|"
                          r"\|\s*(?:ForEach-Object|%)\s*\{[^}]*\bRemove-Item\b|"
                          r"\bxargs\b[^|;&\n]*?\brm\b|\bfind\b[^|;&\n]*?\s(?:-delete\b|-exec(?:dir)?\s+rm\b)", re.I)
# a flag that makes a command destructive; a variable holding such a flag is refused
DANGER_FLAG = re.compile(r"(?:^|\s)-[a-zA-Z]*[rR][a-zA-Z]*(?=\s|$)|--recursive|--no-verify|--no-post-rewrite|--force|"
                         r"--hard|-Recurse|\bhookspath\b|\bRemove-Item\b|\brm\b", re.I)
RECURSIVE_NAMES = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri"}


def _is_recursive(name: str, args: list) -> bool:
    texts = [w[0] for w in args]
    if name == "rm":
        for t in texts:
            if t.startswith("--"):
                if _lng(t, "--recursive", 3):
                    return True
            elif t.startswith("-") and len(t) > 1:
                if len(t) <= 4 and t[1:].isalpha():  # a short cluster: -r, -rf, -fr, -vrf
                    if "r" in t[1:] or "R" in t[1:]:
                        return True
                elif "-recurse".startswith(t.lower()):  # PowerShell -Recurse, -Rec
                    return True
        return False
    if name in ("rmdir", "rd", "del", "erase"):
        return any(t.lower() == "/s" for t in texts)
    if name in ("remove-item", "ri"):
        return any(t.startswith("-") and len(t) >= 2 and "-recurse".startswith(t.lower()) for t in texts)
    return False


# 1027: a deletion after a control word (`if exist X rmdir /s /q Y`, `for ... do rmdir /s /q Y`) is not the head of
# its stage, so head_args does not see it. Only these positions count; `grep rm -rf`, `echo rmdir /s` stay as they were.
CONTROL_WORDS = {"if", "for", "while", "until", "elif", "else", "then", "do"}
RM_RECURSIVE_WORD = re.compile(r"-[a-z]*r[a-z]*|--recursive", re.I)


def _delete_after_control(texts: list[str]) -> bool:
    if not texts or texts[0].lower() not in CONTROL_WORDS:
        return False
    for i, t in enumerate(texts):
        low = t.lower()
        nxt = texts[i + 1] if i + 1 < len(texts) else ""
        if low in ("rmdir", "rd") and nxt.lower() == "/s":
            return True
        if low == "rm" and RM_RECURSIVE_WORD.fullmatch(nxt):
            return True
        if low in ("remove-item", "ri") and any(
                w.startswith("-") and len(w) >= 3 and "-recurse".startswith(w.lower()) for w in texts[i + 1:]):
            return True
    return False


def _has_recursive(pipes) -> bool:
    if any(_is_recursive(name, args) for pipe in pipes for stage in pipe
           for name, args, _ in [cmdparse.head_args(stage)] if name in RECURSIVE_NAMES):
        return True
    return any(_delete_after_control([w[0] for w in stage]) for pipe in pipes for stage in pipe)


def destructive_findings(cmd: str, allow_remote_delete: bool = False) -> list[str]:
    """What in the command is irreversible: git rewrite and revert, disk, reboot, remote services, deletion by
    selection, hook skipping (via git_findings), a variable with a dangerous flag, an opaque (too nested) command."""
    found: list[str] = []
    for pipe in cmdparse.expand(cmd):
        for stage in pipe:
            name, args, dyn_head = cmdparse.head_args(stage)
            for w in stage:
                if not cmdparse.ASSIGN.match(w[0]):
                    break
                if DANGER_FLAG.search(w[0].split("=", 1)[1]):
                    found.append("variable with a destructive flag: " + w[0])
            if name == cmdparse.OPAQUE:
                found.append("command that cannot be read (nested too deep or encoded)")
                continue
            if dyn_head and any(DANGER_FLAG.search(w[0]) for w in args):
                found.append("variable as a command with a destructive flag")
            if any(w[2] and DEV_TARGET.match(w[0]) for w in stage):
                found.append("write to a disk device")
            if name == "git":
                found += git_findings(args, allow_remote_delete, clean_env_off(cmd))
            elif name not in LOOKUP_NAMES and DISK_HOST.search(" ".join(w[0] for w in stage)):
                found.append("disk operation or machine reboot")
    # A command inside a shell (powershell -Command "...", bash -c, ssh) - all its text is the command; in a plain
    # line, quotes are a search pattern (grep "| Remove-Item") and are not counted.
    # the whole text counts only when a shell runs it (the command NAME is a shell, not a `.sh` file in a path)
    wrapped = any(SHELL_NAME.fullmatch(name or "") and not _script_run(name, args)
                  for p in cmdparse.expand(cmd) for st in p for name, args, _ in [cmdparse.head_args(st)])
    text = cmd if wrapped else re.sub(r'"[^"\n]*"|\'[^\'\n]*\'', '""', cmd)
    if PIPED_DELETE.search(text):
        found.append("deletion by selection: file names not seen, first print and review the list")
    if REMOTE_CALL.search(cmd):
        segs = [m.group(0) for m in REMOTE_SEG.finditer(cmd)]
        if re.search(r"\b(?:Invoke-Command|Enter-PSSession)\b", cmd, re.I):
            segs.append(cmd)
        for seg in segs:
            found += ["on remote host: " + m.group(0).strip() for rx in REMOTE_VERBS for m in [rx.search(seg)] if m]
    return list(dict.fromkeys(found))


# 0.10.57 (task 841): one reboot or shutdown of a host the owner listed in guard.reboot_hosts, sent as a single ssh
# command with the remote text in quotes. Anything else around it (a second command, a pipe, a redirection, an
# unquoted or unlisted host) does not match and keeps the old refusal.
DISK_MSG = "disk operation or machine reboot"
REBOOT_SSH = re.compile(r"^\s*ssh(?:\.exe)?\s+(?:-[a-zA-Z]\s+\S+\s+)*(?:[\w.-]+@)?(?P<host>[A-Za-z0-9.-]+)\s+"
                        r"(?:\"(?P<r1>[^\"`$;&|<>]*)\"|'(?P<r2>[^'`$;&|<>]*)')\s*$", re.I)
REBOOT_REMOTE = re.compile(r"^(?:shutdown(?:\.exe)?(?:\s+(?:[/-](?:r|s|fw|f)|[/-]t\s+\d+|\d+))+|"
                           r"(?:Restart|Stop)-Computer(?:\s+-Force)?)\s*$", re.I)


def remote_reboot_host(cmd: str, cfg) -> str | None:
    """The host of `ssh <host> "shutdown /r ..."` (or Restart-Computer / Stop-Computer) when that host is in
    guard.reboot_hosts (addresses, or user@address); else None."""
    m = REBOOT_SSH.match(cmd or "")
    if not m:
        return None
    remote = m.group("r1") if m.group("r1") is not None else m.group("r2")
    if not REBOOT_REMOTE.match(remote.strip()):
        return None
    host = m.group("host").lower()
    listed = {str(h).strip().lower().rsplit("@", 1)[-1] for h in (cfg.get("guard.reboot_hosts") or []) if str(h).strip()}
    return host if host in listed else None


# cat > file <<'EOF' ... EOF (and tee): the heredoc body is written to a file, not executed - its text is not checked
HEREDOC_TO_FILE = re.compile(r"(?:^|[;&(]\s*)(?:cat\b|tee\b)[^\n|]*<<-?\s*(['\"]?)(\w+)\1[^\n|]*\n"
                             r".*?^[ \t]*\2[ \t]*$", re.M | re.S)
HEREDOC_ANY = re.compile(r"(<<-?\s*([\"']?)(\w+)\2[^\n]*)\n.*?(?:\n\s*\3\b[^\n]*|\Z)", re.S)


# --- files with secret names in folders that a deletion will touch (moved from destructive_command_guard, 0.7.0)
OWNER_APPROVED = re.compile(r"#\s*owner-approved\b")
SECRET_NAME = re.compile(r"^\.env(?:\..+)?$|\.(?:pem|key|pfx|p12|ppk|kdbx)$|^id_(?:rsa|ed25519|ecdsa)$", re.I)
SECRET_WORD = re.compile(r"(?:^|[._-])(?:creds?|credentials?|secrets?|passwords?|passwd|tokens?|api[_-]?keys?)(?:[._-]|$)",
                         re.I)
SECRET_WORD_EXT = ("", ".txt", ".json", ".env", ".ini", ".yaml", ".yml", ".toml", ".conf", ".cfg", ".xml", ".csv")
SAMPLE_NAME = re.compile(r"\.(?:example|sample|template)(?:\.|$)|^cacert\.pem$", re.I)
WALK_SKIP = {"node_modules", "site-packages", "__pycache__", ".git", "venv", ".venv"}
WALK_LIMIT = 100000


def secret_name(name: str) -> bool:
    if SAMPLE_NAME.search(name):
        return False
    stem, ext = os.path.splitext(name)
    return bool(SECRET_NAME.search(name) or (ext.lower() in SECRET_WORD_EXT and SECRET_WORD.search(stem)))


def secret_files_in_targets(cmd: str) -> list[str]:
    """Secret-named files inside recursive-deletion folders that the command does not name explicitly."""
    if not _has_recursive(cmdparse.expand(cmd)):
        return []
    roots = [w[0] for pipe in cmdparse.expand(cmd) for stage in pipe for w in stage
             if w[0].startswith("/") or re.match(r"^[A-Za-z]:[\\/]", w[0]) or w[0].startswith("~")]
    text, found, left = cmd.lower(), [], WALK_LIMIT
    for root in roots:
        root = os.path.expanduser(root.replace("\\", "/"))
        if not os.path.isdir(root):
            continue
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in WALK_SKIP]
            left -= len(files) + 1
            if left < 0:
                return found
            found += [os.path.join(folder, f) for f in files
                      if secret_name(f) and os.path.splitext(f)[0].lower() not in text]
    return found


HP = r"core\.hookspath"
HOOKSPATH_C = re.compile(r"\bgit\b[^|;&\n]*?\s(?:-c\s*|--config-env[=\s]\s*)[\"']?" + HP, re.I)
HOOKSPATH_ENV = re.compile(r"\bGIT_CONFIG_(?:PARAMETERS|KEY_\d+)\b[^\n]*?hookspath", re.I)
HOOKSPATH_CFG = re.compile(r"\bgit\b[^|;&\n]*?\sconfig\b([^|;&\n]*)", re.I)
CFG_READ = re.compile(r"\s(?:--get(?:-all|-regexp|-urlmatch)?|--list|-l|--show-origin|--show-scope)\b", re.I)


def hookspath_override(cmd: str) -> bool:
    """True if the command sets, changes or removes core.hooksPath (a way around git hooks). Reads are allowed."""
    if HOOKSPATH_C.search(cmd) or HOOKSPATH_ENV.search(cmd):
        return True
    for m in HOOKSPATH_CFG.finditer(cmd):
        args = m.group(1)
        k = re.search(HP, args, re.I)
        if not k or CFG_READ.search(" " + args):
            continue
        if re.search(r"\s--unset(?:-all)?\b", " " + args, re.I):
            return True
        if re.match(r"[\"']?\s+\S", args[k.end():]):  # a value (even an empty "") follows the key: a write
            return True
    return False


def _value_position(args: list, k: int) -> bool:
    """A substituted word at args[k] is a value, not a flag: the message of -m / -am / -F (a short cluster whose last
    letter takes the value), or a positional after a remote or a path (`git push origin "$BRANCH"`). The subcommand
    (k == 0) and a word after a value-less flag (`git commit -a $X`) may hold `--no-verify`, so they stay refused."""
    if k == 0:
        return False
    prev = args[k - 1][0]
    if prev in MSG_OPTS or re.fullmatch(r"-[A-Za-z]*[mFt]", prev):
        return True
    return k >= 2 and not prev.startswith("-")


def hooks_skipped(cmd: str) -> bool:
    """True if a git command skips hooks: --no-verify (or --no-post-rewrite) on a hook-running subcommand,
    `git commit -n` (clustered too), or a variable / substitution in such a command. Quoted text is a message, not a
    flag; after `--` nothing is a flag."""
    for pipe in cmdparse.expand(cmd):
        for stage in pipe:
            name, args, _ = cmdparse.head_args(stage)
            if name != "git":
                continue
            sub, sargs, _ = _git_parts(args)
            if sub not in HOOK_SKIP_SUBS:
                continue
            for k, (t, dyn, _) in enumerate(args):
                if dyn and t[:1] in ("$", "`") and not _value_position(args, k):
                    return True
            for w in sargs:
                t = w[0]
                if t == "--":
                    break
                if _lng(t, "--no-verify", 6) or _lng(t, "--no-post-rewrite", 9):
                    return True
                if sub == "commit" and t.startswith("-") and not t.startswith("--"):
                    for ch in t[1:]:
                        if ch == "n":
                            return True
                        if ch in SHORT_WITH_VALUE:
                            break
    return False


# Unbounded streams (0.10.2): a command that reads an endless source (/dev/zero, /dev/urandom, /dev/random, `yes`)
# without a limiter in its own pipeline. Incident: `tail -f /dev/zero` in Git Bash allocated about 2.7 GB per second
# (8.3 GB in 3 s) because /dev/zero has no newline and tail buffers the whole stream; the commit limit ran out in a minute.
ENDLESS_DEV = re.compile(r"^(?:if=)?/dev/(?:zero|urandom|random)$")
ECHO_LIKE = {"echo", "printf", "write-host", "write-output"}
# receivers of `yes |` that end by themselves (package managers answer `yes` and exit); any other reader is refused
FINITE_RECEIVERS = {"pip", "pip3", "npm", "pnpm", "yarn", "uv", "pipx", "apt", "apt-get", "dnf", "winget", "choco",
                    "brew", "cargo"}
ENDLESS_TEXT = ("an unbounded stream (/dev/zero, /dev/urandom, /dev/random or yes) is read without a limit. "
                "An unbounded stream such as `tail -f /dev/zero` allocates about 2.7 GB per second and exhausts the commit limit "
                "in under a minute. Bound it instead: `head -c N /dev/zero` or `dd if=/dev/zero bs=1M count=N`. "
                "To keep a pipe's stdin open, use `sleep 86400 | <command>`.")


def _limited(stage: list) -> bool:
    name, args, _ = cmdparse.head_args(stage)
    texts = [w[0] for w in args]
    if name == "head" and any(t.startswith("-") for t in texts):
        return True
    return any(re.match(r"^count=\d", t) for t in texts)


def endless_stream(cmd: str) -> bool:
    """True when a pipeline reads an unbounded stream with no limiter, or `yes` feeds a reader that never ends.

    Quoted text and heredoc bodies are not commands, so an echo or a heredoc that mentions the device is allowed.
    `yes | <command>` is allowed unless the reader is tail, cat or tac (or nothing); the reader must end by itself.
    """
    text = HEREDOC_ANY.sub(lambda m: m.group(1) + "\n", cmd)
    for pipe in cmdparse.expand(text):
        limited = any(_limited(stage) for stage in pipe)
        for k, stage in enumerate(pipe):
            name, args, _ = cmdparse.head_args(stage)
            if name == "yes":  # `yes | <receiver>` is fine when the receiver ends by itself
                nxt = cmdparse.head_args(pipe[k + 1])[0] if k + 1 < len(pipe) else ""
                if k + 1 >= len(pipe) or not (nxt in FINITE_RECEIVERS or nxt == "head"):
                    return True
            if name in ECHO_LIKE:
                continue
            if not limited and any(ENDLESS_DEV.match(w[0]) for w in stage):
                return True
    return False


# --- model files
WRITE_NAMES = {"rm", "del", "erase", "remove-item", "ri", "rd", "rmdir", "mv", "move", "move-item", "mi", "ren",
               "rename", "rename-item", "rni", "dd", "truncate", "install", "unlink", "shred", "tee", "ln", "rsync",
               "set-content", "add-content", "out-file", "clear-content", "chmod", "chown", "tar", "zip", "7z",
               "xcopy", "robocopy"}
COPY_NAMES = {"cp", "copy", "copy-item"}  # only the destination (last word) is written
DELETE_NAMES = {"rm", "del", "erase", "remove-item", "ri"}
INTERP_NAMES = {"python", "python3", "py", "node", "perl", "ruby", "pwsh", "powershell"}
WRITE_CODE = re.compile(r"remove|unlink|rename|replace|rmtree|truncate|write|rmdir|Remove-Item|Copy-Item|"
                        r"Move-Item|Set-Content|Out-File|Add-Content|Delete|open\([^)]*['\"][wax]", re.I)


def _targets(name: str, args: list, stage: list) -> list[tuple[str, bool]]:
    """(text, dyn) of the words that the command writes, moves or deletes."""
    out = [(w[0], w[1]) for w in stage if w[2]]  # redirection targets: > file
    texts = [w[0] for w in args]
    if name in COPY_NAMES:
        if args:
            out.append((args[-1][0], args[-1][1]))
    elif name in WRITE_NAMES:
        out += [(w[0], w[1]) for w in args]
    elif name == "sed" and any(t.startswith("-i") or t == "--in-place" for t in texts):
        out += _sed_files(args)
    elif name in ("curl", "wget"):
        out += _download_targets(name, args)  # only the value of the output option is written (not the URL)
    elif name in INTERP_NAMES:
        for k, w in enumerate(args[:-1]):
            if re.fullmatch(r"-(?:c|command)", w[0], re.I):
                if WRITE_CODE.search(args[k + 1][0]):
                    out.append((args[k + 1][0], args[k + 1][1]))
                break
    return out


def _download_targets(name: str, args: list) -> list[tuple[str, bool]]:
    """The file that curl -o / --output or wget -O / --output-document writes (value after the option, or attached)."""
    letter = "o" if name == "curl" else "O"
    long_opt = "--output" if name == "curl" else "--output-document"
    out, k = [], 0
    while k < len(args):
        t, dyn = args[k][0], args[k][1]
        if t == long_opt and k + 1 < len(args):
            out.append((args[k + 1][0], args[k + 1][1]))
            k += 2
            continue
        if t.startswith(long_opt + "="):
            out.append((t[len(long_opt) + 1:], dyn))
        else:
            m = re.fullmatch(r"-[A-Za-z]*?" + letter + r"(.*)", t)  # -o FILE, -oFILE, -so FILE, -sLo FILE
            if m and not t.startswith("--"):
                if m.group(1):
                    out.append((m.group(1), dyn))
                elif k + 1 < len(args):
                    out.append((args[k + 1][0], args[k + 1][1]))
                    k += 2
                    continue
        k += 1
    return out


def _sed_files(args: list) -> list[tuple[str, bool]]:
    """The files of `sed -i`: the words after the script (the script is the first word unless -e/-f gives it).
    The script is not a path: a `*` of a regex (markdown bold) is no mask (0.10.23, false ban on morning.md)."""
    files, has_script, skip = [], False, False
    for w in args:
        t = w[0]
        if skip:
            skip = False
            continue
        if t in ("-e", "-f", "--expression", "--file"):
            has_script, skip = True, True
            continue
        if re.match(r"(?:--expression|--file)=|-[ef]\S", t):
            has_script = True
            continue
        if t.startswith("-") and t != "-":
            continue  # -i, -n, -E, -r, -s
        if not has_script:
            has_script = True  # the script word
            continue
        files.append((w[0], w[1]))
    return files


def _last_ext(raw: str) -> str | None:
    """Literal extension of the last path segment (`out.txt` -> `txt`); None when there is none."""
    m = re.search(r"\.([A-Za-z0-9]+)$", re.split(r"[\\/]", raw)[-1])
    return m.group(1).lower() if m else None


def _may_be_model(raw: str, exts: list[str]) -> bool:
    """A mask or a variable path may name a model file only when its extension is a model extension or unknown:
    `*.o`, `$TMP/out.txt` do not, `*`, `*.*`, `$DIR/model` and `build/*` do (false bans on temp folders otherwise)."""
    if not exts:
        return True
    ext = _last_ext(raw)
    if ext is None or re.search(r"[*?\[]", ext):
        return True
    return ext in {e.lower() for e in exts}


def _path_hit(tok: str, dyn: bool, ext_re, protected: list[str], exempt: list[str], exts: list[str] | None = None) -> bool:
    """True if a written target is a model file, a mask or a variable path outside the exempt folders, or anything
    inside a protected folder (hooks.protected_dirs)."""
    raw = tok.strip()
    if not raw or raw.startswith("-"):
        return False
    np = posixpath.normpath(norm(raw)) if raw else ""  # `..` is resolved before the comparison
    if any(p and p in np for p in protected):
        return True
    if any(f"/{e}/" in f"/{np}/" for e in exempt):
        return False
    model = ext_re is not None and ext_re.search(raw) is not None
    mask = re.search(r"[*?]", raw) is not None and _may_be_model(raw, exts or [])
    variable = dyn and "/" in raw and _may_be_model(raw, exts or [])
    return model or mask or variable


def secret_block_reason(secrets: list[str]) -> str:
    return ("a folder the deletion will touch contains files with secret names: " + "; ".join(secrets[:10]) +
            ". Move such a file to a password manager, or name it in the command as an exception; "
            "the owner-approved marker does not lift this ban.")


OWN_REGISTRY = re.compile(r"own-test-files\.txt", re.I)
PROTECTED_OTHER = re.compile(r"orchestra\.json|delete-allow\.txt|presence\.json", re.I)
DELETE_ARG_NAMES = DELETE_NAMES | {"rmdir", "rd"}


def _model_words(cmd: str, cfg) -> list[str]:
    """Words of the command with a model extension (hooks.model_extensions) - the paths the owner must have named."""
    exts = [e.strip().lstrip(".") for e in cfg.get("hooks.model_extensions") if e.strip().lstrip(".")]
    if not exts:
        return []
    word = re.compile(r"[^\s\"'`;|&<>]*\.(?:" + "|".join(re.escape(e) for e in exts) + r")(?![\w])", re.I)
    return list(dict.fromkeys(m.group(0) for m in word.finditer(cmd)))


def _delete_args(pipes) -> list[str]:
    """Targets of the deletion commands (rm, Remove-Item, rd ...) of a parsed command, without flags."""
    out: list[str] = []
    for pipe in pipes:
        for stage in pipe:
            name, args, _ = cmdparse.head_args(stage)
            if name in DELETE_ARG_NAMES:
                out += [w[0] for w in args if w[0] and not w[0].startswith("-")]
    return list(dict.fromkeys(out))


HEREDOC_BODY = re.compile(r"<<-?\s*([\"']?)(\w+)\1[^\n]*\n(.*?)(?:^[ \t]*\2[ \t]*$|\Z)", re.M | re.S)
ASK_PREFIX = "[ask] "  # check() returns (True, ASK_PREFIX + text): allowed by the owner's yes, confirmed in the window


def bypass_mode(payload: dict | None) -> bool:
    return guard_decision.bypass(payload)


def _protected_writes(raw_cmd: str, pipes) -> list[str]:
    """Write targets (or code bodies) that name a protected setting: redirects, tee, cp, sed -i, interpreter code
    with a write call, git checkout/restore of the file. The name alone does not count (grep, cat, diff read)."""
    hits: list[str] = []
    interpreter = False
    for pipe in pipes:
        for stage in pipe:
            name, args, _ = cmdparse.head_args(stage)
            interpreter = interpreter or name in INTERP_NAMES
            hits += [tok for tok, _dyn in _targets(name, args, stage) if PROTECTED_FILE.search(tok)]
            if name == "git":
                sub, sargs, _ = _git_parts(args)
                if sub in ("checkout", "restore"):
                    hits += [w[0] for w in sargs if PROTECTED_FILE.search(w[0])]
    if interpreter:  # code of a heredoc: `python - <<EOF ... open('orchestra.json', 'w') ... EOF`
        for m in HEREDOC_BODY.finditer(raw_cmd):
            body = m.group(3)
            if WRITE_CODE.search(body) and PROTECTED_FILE.search(body):
                hits.append(body)
    return hits


_HINT_BUSY = [False]  # 0.10.74 (task 1023): the check of a suggested command does not suggest again


def _delete_hint(cmd: str, cfg, cwd: str | None, lines: list[str]) -> list[str]:
    """0.10.74 (task 1023): ready commands for a refused deletion. Shown only when every suggested line passes
    recursive_allowed AND the full check; any line that fails - no suggestion (the old refusal)."""
    if _HINT_BUSY[0]:
        return []
    cands = deletion.hint_candidates(cmd)
    if not cands:
        return []
    _HINT_BUSY[0] = True
    try:
        for c in cands:
            if not deletion.recursive_allowed(c, lines) or not check(c, cfg, cwd)[0]:
                return []
        return cands
    except Exception:
        return []
    finally:
        _HINT_BUSY[0] = False


def _hint_block(kind: str, cands: list[str], file_name: str) -> tuple[bool, str]:
    return block(kind + ": its paths are inside the roots approved in " + str(file_name) + ", so the refusal is about "
                 "how the command is written (ssh options, a variable, a chain or a comment), not about the paths. "
                 "Run one command per path, with nothing else in it: " + " ; ".join("`" + c + "`" for c in cands) + ". "
                 "Check the result with a separate command that only lists the path.")


def check(cmd: str, cfg, cwd: str | None = None, payload: dict | None = None) -> tuple[bool, str]:
    """(allowed, reason). cfg - a config.Config instance; cwd - session folder (default: current directory);
    payload - the hook input (transcript_path for the owner's approval evidence)."""
    if len(cmd) > MAX_COMMAND_CHARS:
        return block(f"the command is longer than {MAX_COMMAND_CHARS} characters: split it into several commands")
    raw_cmd = cmd  # before heredoc stripping: the `cat <<EOF > file` write is checked by shell_repo_writes
    cmd = HEREDOC_TO_FILE.sub("", cmd)
    secrets = secret_files_in_targets(cmd)
    if secrets:
        return block(secret_block_reason(secrets))
    # Hard bans (git rewrite, prod, recursive deletion) are NOT lifted by the `# owner-approved` marker: the marker
    # lifts only the "ask the owner" decisions in guard_decision.py (guard.owner_approved_bypass).
    if endless_stream(raw_cmd):
        return block(ENDLESS_TEXT)
    if hookspath_override(cmd):
        return block("overriding core.hooksPath bypasses the git hooks (same as --no-verify): -c core.hooksPath, "
                     "git config core.hooksPath <value> or --unset, GIT_CONFIG_* with hooksPath are forbidden. "
                     "Reading it (git config --get core.hooksPath) is allowed. Fix the hook instead, or ask the owner.")
    if hooks_skipped(cmd):
        return block("skipping git hooks is forbidden: --no-verify (and --no-post-rewrite) on commit, merge, push, am, "
                     "cherry-pick, revert, rebase, and git commit -n. Fix what the hook reports, or ask the owner. "
                     "A variable or substitution in such a git command is refused too. "
                     "Mentioning the flag inside a quoted message or an echo/grep is allowed.")
    marker = bool(OWNER_APPROVED.search(raw_cmd)) and bool(cfg.get("guard.owner_approved_bypass"))
    pipes = cmdparse.expand(cmd)
    lifted = False  # an owner's approval in the transcript lifts a ban of this command (consumed once, at the end)
    # Protected settings are checked by their write targets, not by the raw text: `grep rm orchestra.json` reads.
    protected_hits = _protected_writes(raw_cmd, pipes)
    if protected_hits:
        # Only the registry of own test files may be added from shell, and only with the owner's evidence (0.10.23):
        # the marker, and every model path of the command named in the owner's recent approval.
        registry_only = all(OWN_REGISTRY.search(h) and not PROTECTED_OTHER.search(h) for h in protected_hits)
        model_paths = _model_words(cmd, cfg)
        if not (marker and registry_only and model_paths and owner_approval.approved(payload, cfg, model_paths)):
            return block("a protected orchestra-kit setting (orchestra.json, delete-allow.txt, own-test-files.txt, "
                         "presence.json) is not written from shell by the model: the owner edits it by hand. "
                         "Name the exact change in chat and ask the owner.")
        lifted = True
    found = destructive_findings(cmd, bool(cfg.get("guard.allow_remote_branch_delete")))
    # 0.10.57 (task 841): a reboot of a host listed in guard.reboot_hosts needs the owner's yes naming that host
    reboot_host = remote_reboot_host(cmd, cfg) if found else None
    if reboot_host and all(f == DISK_MSG or f.startswith("on remote host: ") for f in found):
        if not owner_approval.named_approved(payload, cfg, [reboot_host]):
            return block("reboot or shutdown of the listed host " + reboot_host + " needs the owner's yes in chat that "
                         "names the address " + reboot_host + " (for example 'yes, reboot " + reboot_host + "'). One "
                         "yes lifts one command. Other reboots, disks and hosts not in guard.reboot_hosts are refused.")
        lifted = True
        found = []
    if found:
        git_found = [f for f in found if f.startswith(("git", GIT_REVERT))]
        if git_found:
            # Three kinds are lifted by the owner's yes naming the exact object (git_lift); the rest never is.
            live_reasons: list[str] = []
            needs = None if len(git_found) != len(found) else git_lift(pipes, cwd or os.getcwd(), cmd, cfg,
                                                                       reasons=live_reasons)
            if needs is None or (needs and not owner_approval.named_approved(payload, cfg, needs)):
                if live_reasons:  # 0.10.53: the refusal names the file and its age (a live copy)
                    return block("worktree remove refused: " + "; ".join(live_reasons) + ". The yes must name the "
                                 "folder exactly; the archive does not lift this.")
                return block("destructive git commands (reset --hard / rebase / force push / clean -f / stash clear) "
                             "require explicit approval: " + "; ".join(git_found) + ". Show the command and ask first. "
                             "Branch deletion, stash drop, worktree remove --force and restoring the working folder are "
                             "lifted by the owner's yes in chat that names this exact branch, stash@{N} or folder (the owner's "
                             "prompt or the answer of a question dialog), one yes per command. No yes is needed when the work "
                             "is saved in the archive (guard.archive_dir) as the same patch: the stash or the uncommitted "
                             "changes of the folder. A branch not merged into origin/main needs no yes when the archive "
                             "holds its verified bundle at the current tip: run `bash scripts/branch_archive.sh <branch>` "
                             "of the orchestra-kit plugin first (0.10.55). "
                             "Clean-up of a branch merged into origin/main or into the project's work branch (git.work_branch) "
                             "needs no yes (a squash "
                             "merge is recognised by the file contents; the check uses the local refs, so run "
                             "`git fetch` first if the merge is recent).")
            lifted = lifted or bool(needs)
        else:
            if "variable as a command with a destructive flag" in found:
                hint = _delete_hint(cmd, cfg, cwd, read_lines(cfg.path("hooks.delete_allow_file")))
                if hint:
                    return _hint_block("variable as a command with a destructive flag refused",
                                       hint, cfg.get("hooks.delete_allow_file"))
            return block("irreversible or prod-affecting action: " + "; ".join(found) + ". Only the user runs such an "
                     "action, after an explicit 'yes' for this very action; for mass operations, do one object first.")

    if _has_recursive(pipes):
        # the owner's recent approval naming every deleted path lifts the ban (owner_approval.py), like the marker
        # of a model file below; the hard bans above are not lifted
        recursive_ok = deletion.recursive_allowed(cmd, read_lines(cfg.path("hooks.delete_allow_file")))
        # the agent's own registered test artifacts, unreferenced (artifacts.py, 0.10.42): no question
        if not recursive_ok:
            recursive_ok = artifacts.recursive_allowed(cmd, cfg)
        # 0.10.48: a folder the agent created, all of whose files are the agent's registered files (agent_registry.py)
        if not recursive_ok:
            recursive_ok = agent_registry.recursive_own_folder(cmd, cfg)
        # 0.10.52: one agent test folder of hooks.agent_test_dirs (`<N>` = one folder name): no yes (task 676)
        if not recursive_ok:
            recursive_ok = deletion.agent_test_allowed(cmd, list(cfg.get("hooks.agent_test_dirs") or []))
        # 0.10.64 (task 676): a folder inside a linked working copy - no model file, the copy not live: no yes
        if not recursive_ok:
            recursive_ok = worktree_inner_allowed(cmd, cwd or os.getcwd(), cfg)
        if not recursive_ok and marker:
            named = _delete_args(pipes)
            recursive_ok = bool(named) and owner_approval.approved(payload, cfg, named)
            lifted = lifted or recursive_ok
        if not recursive_ok:
            delete_file = cfg.get("hooks.delete_allow_file")
            hint = _delete_hint(cmd, cfg, cwd, read_lines(cfg.path("hooks.delete_allow_file")))
            if hint:
                return _hint_block("recursive deletion refused", hint, delete_file)
            return block("recursive deletion requires explicit user confirmation: name the exact paths and ask. "
                         f"Approved roots are in {cfg.get('hooks.delete_allow_file')} (absolute paths, no variables).")

    ext_list = [e.strip().lstrip(".") for e in cfg.get("hooks.model_extensions") if e.strip().lstrip(".")]
    protected = [norm(x) for x in cfg.get("hooks.protected_dirs")]
    # 0.10.48: files with an own extension (hooks.own_test_extensions) inside a zone (hooks.own_test_zones) are read-only
    # from shell too, unless the agent's registry has them; outside the zones they are not touched
    own_zone = bool(agent_registry.zone_roots(cfg)) and agent_registry.own_ext_re(cfg) is not None
    own_exts = agent_registry.own_ext_list(cfg)
    if ext_list or protected or own_zone:
        ext_re = (re.compile(r"\.(?:" + "|".join(re.escape(e) for e in ext_list) + r")(?![\w])", re.I)
                  if ext_list else None)
        exempt = [norm(x) for x in cfg.get("hooks.model_exempt_dirs")]
        # own test files: the owner's registry (own-test-files.txt) and the files the agent created (agent_registry.py)
        reg_lines = read_lines(own_registry_path(cfg))
        agent_lines = agent_registry.read_paths(cfg)  # 0.10.48: zone lines outrank the forbidden roots (0.10.49)
        zones = agent_registry.zone_roots(cfg)
        forbidden = list(cfg.get("hooks.own_test_forbidden"))
        hits: list[str] = []
        for pipe in pipes:
            for stage in pipe:
                name, args, _ = cmdparse.head_args(stage)
                for tok, dyn in _targets(name, args, stage):
                    zone_hit = own_zone and not dyn and agent_registry.own_zone_file(cfg, tok)
                    if not zone_hit and not _path_hit(tok, dyn, ext_re, protected, exempt, ext_list):
                        continue
                    if name in DELETE_NAMES and deletion.own_test_allowed(
                            cmd, tok, reg_lines, forbidden, list(ext_list) + own_exts,
                            agent_lines=agent_lines, zones=zones):
                        continue
                    hits.append(tok)
        # the owner's own yes (owner_approval.py): the marker and every named path in his recent approval
        if hits and not (marker and owner_approval.approved(payload, cfg, hits)):
            return block("model files outside the allowed folders are read-only from shell (the user's source "
                         "files and earlier results); masks and variable paths there too. The agent's own "
                         "test file: add the exact path to "
                         f"{cfg.get('paths.state_dir')}/own-test-files.txt (the owner's yes names it in chat), then "
                         "delete it with a separate rm command. Or, after the owner's yes within "
                         f"{cfg.get('guard.owner_approval_minutes')} minutes that names this exact path in chat, "
                         "add the comment `# owner-approved` to the command.")
        lifted = lifted or bool(hits)
    if cfg.get("guard.shell_repo_writes"):
        hit = shell_repo_writes.find_write(raw_cmd, cwd or os.getcwd(), cfg.project_dir,
                                           list(cfg.get("guard.shell_repo_writes_exempt")))
        if hit:
            return block(hit)
    if lifted:
        # the owner's yes lifts this command once: the evidence is spent (a second command needs a new yes)
        owner_approval.consume(payload, cfg)
        if not bypass_mode(payload):
            # outside bypassPermissions the native confirmation window is the owner's answer to this command
            return True, ASK_PREFIX + "the owner's yes in chat names this action: confirm it in the window"
    return True, ""


def main() -> int:
    try:
        from config import load  # noqa: E402
        data = json.loads(sys.stdin.buffer.read().decode('utf-8-sig', 'replace') or '{}')
        cmd = (data.get("tool_input") or {}).get("command") or ""
        if not cmd:
            return 0
        # Settings do not crash (0.7.3): a broken file or a foreign key - a warning on stderr; the guard works
        # with the other values (built-in bans stay).
        cfg = load()
        ok, reason = check(cmd, cfg, str(data.get("cwd") or "") or None, data)
        if ok and reason.startswith(ASK_PREFIX):
            print(json.dumps(guard_decision.ask(reason[len(ASK_PREFIX):]), ensure_ascii=True))
            return 0
        if ok:
            # interpreter writes into tracked git files: the owner decides (ask); not a hard ban.
            # guard.interpreter_writes (default true): false - the ask rule is silent.
            hit = None
            if cfg.get("guard.interpreter_writes"):
                hit = shell_repo_writes.find_interpreter_write(
                    cmd, str(data.get("cwd") or "") or os.getcwd(), cfg.project_dir,
                    list(cfg.get("guard.shell_repo_writes_exempt")))
            if hit:
                out = guard_decision.verdict(data, hit)
                if out is not None:
                    print(json.dumps(out, ensure_ascii=True))
            return 0
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=True), file=sys.stderr)
        return 2
    except Exception:
        return 0  # fail-open


if __name__ == "__main__":
    sys.exit(main())
