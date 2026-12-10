#!/usr/bin/env python
"""Guard of pushes to public repositories.

Only repositories listed in `public_push.repos` (owner/name; the default is the plugin's public repository, so the
guard does not depend on which project the session runs in; an empty list - the guard is silent).

Hook mode (no argument, PreToolUse[Bash|PowerShell]): a `git push` to a listed repository is checked:
  1. private words: lines of the owner's word list (a file outside the repository,
     `public_push.private_words_file`) in the added lines, commit messages or authors of the commits the push adds
     (not yet on the remote; a new branch does not rescan the published history). A match denies the push; the word
     itself is not printed.
  2. approval: the range <remote>/<branch>..HEAD (or the whole history of HEAD for a new branch) must be approved
     by the main session for the exact current HEAD. Without approval the push is denied with the `show` command.
  3. an approve call from a subagent (the hook data has `agent_id`) is denied.

CLI modes (run by the owner's session through scripts/public_review.sh):
  show <repo-dir> <a>..<b>      prints the full patch of the range (git log -p) and the hash of that text
  approve <repo-dir> <a>..<b> <hash>
                                records the approval, only after `show` with the same hash for the same range

Why the full patch and not the net diff: a leak added in one commit and removed in the next stays in the history.
`git log -p` shows every added line of every commit of the range.

Fail-closed: when `public_push.repos` is not empty and the check of a push command fails, the push is denied.
State: `public_review.jsonl` in `<CLAUDE_PLUGIN_DATA>/state` (outside the repository). The CLI refuses show and approve
without CLAUDE_PLUGIN_DATA; the push denial prints it as a prefix for the owner's commands.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import config

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
# A push is a `git` word followed only by git's own options (-C <dir>, -c key=value, --flags) and then `push`,
# anywhere in the command: `env X=1 git push`, `time git push`, `xargs git push`, `bash -c "git push"` all count.
# Text that does not have `git` right before `push` is not a push (`git diff a..fix/x-push-y`, `echo 'a push'`).
# The cost of a false positive is a denied push with a message, so a doubt counts as a push (`echo 'git push'`).
GIT_OPTIONS = r"""(?:\s+(?:-C|-c)\s+(?:"[^"]*"|'[^']*'|[^\s;&|"']+)|\s+--?[A-Za-z][\w.-]*(?:=\S*)?)*"""
PUSH_RE = re.compile(r"""\bgit(?:\.exe)?""" + GIT_OPTIONS + r"""\s+push(?![\w-])""")
APPROVE_RE = re.compile(r"public_review\.(?:sh|py)[^;&|\n]*?\sapprove\b")
LOG_NAME = "public_review.jsonl"


class CheckError(RuntimeError):
    """The check could not run: the caller denies the push (fail-closed)."""


def repo_of_url(url: str) -> str:
    """owner/name from a remote URL (https, ssh, scp-like); empty string if it does not look like one."""
    m = re.search(r"[:/]([^/:\s]+/[^/\s]+?)(?:\.git)?/?\s*\Z", url.strip())
    return m.group(1).lower() if m else ""


def _git(cwd: str, *args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CheckError(f"git {args[0]}: {exc}") from exc
    if r.returncode != 0:
        raise CheckError(f"git {args[0]} failed: {r.stderr.strip()[:200]}")
    return r.stdout


def _rev(cwd: str, ref: str) -> str:
    """Full SHA of a commit, or empty string when the ref does not exist."""
    if ref == EMPTY_TREE:
        return ref
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--verify", "-q", ref + "^{commit}"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    return r.stdout.strip() if r.returncode == 0 else ""


def _range_args(a: str, b: str) -> list[str]:
    return [b] if a == EMPTY_TREE else [f"{a}..{b}"]


def _state_file() -> Path:
    return config.state_dir() / LOG_NAME


def _load_rows() -> list[dict]:
    path = _state_file()
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _append(row: dict) -> None:
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=True) + "\n")


def _repo_name(cwd: str) -> str:
    repo = repo_of_url(_git(cwd, "remote", "get-url", "origin"))
    if not repo:
        raise CheckError("origin is not a GitHub-style URL")
    return repo


def show(repo_dir: str, rng: str) -> int:
    """Print the patch of a..b and remember its hash. Returns the exit code."""
    a_s, _, b_s = rng.partition("..")
    if not b_s:
        print("show: the range must look like a..b", file=sys.stderr)
        return 2
    a = a_s if a_s == EMPTY_TREE else _rev(repo_dir, a_s)
    b = _rev(repo_dir, b_s)
    if not a or not b:
        print("show: unknown commit in the range", file=sys.stderr)
        return 2
    text = _git(repo_dir, "log", "--no-color", "-p", "--format=COMMIT %H%nAuthor %an <%ae>%nSubject %s%n",
                *_range_args(a, b))
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    _append({"kind": "show", "repo": _repo_name(repo_dir), "a": a, "b": b, "hash": digest, "ts": int(time.time())})
    sys.stdout.write(text)
    sys.stdout.write(f"\nSHOW-HASH: {digest}\nRange: {a}..{b}\n")
    return 0


def approve(repo_dir: str, rng: str, digest: str) -> int:
    a_s, _, b_s = rng.partition("..")
    a = a_s if a_s == EMPTY_TREE else _rev(repo_dir, a_s)
    b = _rev(repo_dir, b_s)
    repo = _repo_name(repo_dir)
    if not a or not b:
        print("approve: unknown commit in the range", file=sys.stderr)
        return 2
    shown = [r for r in _load_rows() if r.get("kind") == "show" and r.get("repo") == repo
             and r.get("a") == a and r.get("b") == b]
    if not shown or shown[-1].get("hash") != digest:
        print("approve refused: run show for this range first and pass its SHOW-HASH", file=sys.stderr)
        return 1
    _append({"kind": "approve", "repo": repo, "a": a, "b": b, "hash": digest, "ts": int(time.time())})
    print(f"approved {repo} {a}..{b}")
    return 0


def _unquote(text: str) -> str:
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'" else text


MSYS_DRIVE_RE = re.compile(r"^/([A-Za-z])(?=/|$)(.*)$")


def _native_path(path: str) -> str:
    """Git Bash path `/c/Users/...` -> `C:/Users/...` (what git and os.path expect on Windows); other paths unchanged."""
    m = MSYS_DRIVE_RE.match(path)
    if not m:
        return path
    return f"{m.group(1).upper()}:{m.group(2) or '/'}"


def _push_dir(cmd: str, cwd: str) -> str:
    """Folder the push runs in: `cd <dir>` before the push and `git -C <dir>` both count (relative to the hook cwd)."""
    m = PUSH_RE.search(cmd)
    folder = _native_path(cwd)
    cds = re.findall(r"""(?:^|[;&|(\n])\s*cd\s+("[^"]*"|'[^']*'|[^\s;&|]+)""", cmd[:m.start()])
    if cds:
        folder = os.path.join(folder, _native_path(_unquote(cds[-1])))
    dash_c = re.search(r"""\s-C\s+("[^"]*"|'[^']*'|[^\s;&|]+)""", m.group(0))
    if dash_c:
        folder = os.path.join(folder, _native_path(_unquote(dash_c.group(1))))
    return folder


def _push_parts(cmd: str) -> tuple[str, str | None]:
    """(remote name or URL, refspec or None) of a push command. Flags that push many refs are refused (not checkable)."""
    rest = re.split(r"[;&|\n]", cmd[PUSH_RE.search(cmd).end():])[0]
    tokens = [_unquote(t) for t in rest.split()]
    if any(t in ("--all", "--mirror", "--tags") or t.startswith("--all=") for t in tokens):
        raise CheckError("--all, --mirror and --tags push several refs; push one branch with a refspec")
    pos = [t for t in tokens if not t.startswith("-")]
    remote = pos[0] if pos else "origin"
    return remote, (pos[1] if len(pos) > 1 else None)


def _private_words(path_text: str) -> list[str]:
    if not path_text:
        return []
    path = Path(os.path.expanduser(path_text))
    if not path.is_file():
        return []
    words = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        word = line.strip()
        if word and not word.startswith("#"):
            words.append(word.lower())
    return words


def _private_hit(cwd: str, rev_args: list[str], words: list[str]) -> str | None:
    """Where the first match is (commit and kind of text), never the word itself; None if no match."""
    if not words:
        return None
    current = ""
    for line in _git(cwd, "log", "--no-color", "-p", "--format=COMMIT:%H", *rev_args).splitlines():
        if line.startswith("COMMIT:"):
            current = line[7:15]
        elif line.startswith("+") and not line.startswith("+++"):
            if any(w in line[1:].lower() for w in words):
                return f"added line in commit {current}"
    meta = _git(cwd, "log", "--no-color", "--format=COMMIT:%h%n%an%n%ae%n%B", *rev_args)
    for line in meta.splitlines():
        if line.startswith("COMMIT:"):
            current = line[7:]
        elif line.strip() and any(w in line.lower() for w in words):
            return f"commit message or author in commit {current}"
    return None


def _approved(rows: list[dict], repo: str, a: str, b: str) -> bool:
    return any(r.get("kind") == "approve" and r.get("repo") == repo and r.get("a") == a and r.get("b") == b
               for r in rows)


def check_push(cmd: str, cwd: str, cfg: Any, rows: list[dict] | None = None) -> str | None:
    """Reason to deny the push, or None (allowed or not a listed repository)."""
    repos = [str(x).lower() for x in (cfg.get("public_push.repos") or [])]
    if not repos or not PUSH_RE.search(cmd):
        return None
    cwd = _push_dir(cmd, cwd)
    remote, refspec = _push_parts(cmd)
    is_url = "/" in remote or ":" in remote
    url = remote if is_url else _git(cwd, "remote", "get-url", remote).strip()
    repo = repo_of_url(url)
    if repo not in repos:
        return None
    # refspec: src[:dst], a leading + is ignored; no refspec - the current branch to the same name.
    if refspec is None:
        src = "HEAD"
        dst = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD").strip()
    elif ":" in refspec:
        src, dst = refspec.lstrip("+").split(":", 1)
        src = src or ""
    else:
        src = dst = refspec.lstrip("+")
    dst = dst.replace("refs/heads/", "", 1)
    if not src:
        return None  # a branch deletion sends no commits
    head = _rev(cwd, src)
    if not head:
        raise CheckError(f"the source of the push does not resolve: {src}")
    base = "" if is_url else _rev(cwd, f"{remote}/{dst}")
    # Commits already on the remote are not new: the word check scans only what this push adds. An existing branch:
    # base..head. A new branch: head minus every remote-tracking ref of the remote (0.10.43; before, the whole history
    # of a new branch was scanned, so a word in published main blocked every new branch). A URL names no ref: all.
    if base:
        not_args = ["--not", base]
    elif is_url:
        not_args = []
    else:
        not_args = ["--not", f"--remotes={remote}"]
    commits = [c for c in _git(cwd, "rev-list", head, *not_args).split() if c]
    if not commits:
        return None
    hit = _private_hit(cwd, [head, *not_args], _private_words(str(cfg.get("public_push.private_words_file") or "")))
    if hit:
        return (f"public push blocked: a private word from the owner's list is in the pushed text ({hit}). "
                "The word is not printed. Remove it from the commits of this branch and push again.")
    a = base or EMPTY_TREE  # the approval range is the whole history of a new branch (unchanged)
    if rows is None:
        rows = _load_rows()
    if _approved(rows, repo, a, head):
        return None
    rng = f"{a}..{head}"
    return "\n".join([
        f"public push blocked: {repo} gets {len(commits)} commit(s) and the main session has not approved "
        f"the range {rng} for this HEAD.",
        "Read the full patch of the range (the owner's session, not a subagent):",
        f"  {_env_prefix()}bash \"${{CLAUDE_PLUGIN_ROOT}}/scripts/public_review.sh\" show \"{cwd}\" {rng}",
        "Then approve with the SHOW-HASH it prints, with the same CLAUDE_PLUGIN_DATA prefix. "
        "A new HEAD needs a new show and approve.",
    ])


def _env_prefix() -> str:
    """`CLAUDE_PLUGIN_DATA="<folder>" ` for the owner's shell. The hook reads its state from
    <CLAUDE_PLUGIN_DATA>/state; a shell without the variable would write to another folder (0.10.33)."""
    base = os.environ.get("CLAUDE_PLUGIN_DATA", "")
    return f'CLAUDE_PLUGIN_DATA="{base}" ' if base else ""


def _deny(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}, ensure_ascii=True))


def _cli(argv: list[str]) -> int:
    if argv[1] in ("show", "approve") and not os.environ.get("CLAUDE_PLUGIN_DATA"):
        # Without the variable show and approve write to another folder than the hook reads: refuse, do not guess.
        print("error: CLAUDE_PLUGIN_DATA is not set. Run the command with the CLAUDE_PLUGIN_DATA=\"...\" prefix "
              "printed in the push denial message (the hook's state folder).", file=sys.stderr)
        return 2
    try:
        if argv[1] == "show" and len(argv) == 4:
            return show(argv[2], argv[3])
        if argv[1] == "approve" and len(argv) == 5:
            return approve(argv[2], argv[3], argv[4])
    except CheckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("usage: public_review.sh show <repo-dir> <a>..<b> | approve <repo-dir> <a>..<b> <hash>", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if len(argv) > 1:
        return _cli(argv)
    data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace") or "{}")
    cmd = str((data.get("tool_input") or {}).get("command") or "")
    if not cmd or not (PUSH_RE.search(cmd) or APPROVE_RE.search(cmd)):
        return 0
    cfg = config.load()
    if not (cfg.get("public_push.repos") or []):
        return 0
    if APPROVE_RE.search(cmd) and data.get("agent_id"):
        _deny("public review: approve is for the main session only; a subagent cannot approve a public push.")
        return 0
    cwd = str(data.get("cwd") or "") or os.getcwd()
    try:
        reason = check_push(cmd, cwd, cfg)
    except Exception as exc:  # noqa: BLE001 - fail-closed: the push is refused, the error is named
        reason = (f"public push blocked: the check failed ({type(exc).__name__}: {str(exc)[:200]}). "
                  "public_push.repos is set, so the push is refused until the check runs.")
    if reason:
        _deny(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
