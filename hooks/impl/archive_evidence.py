#!/usr/bin/env python
"""archive_evidence.py - proof that git work is saved in the project archive before it is dropped (0.10.43).

The owner's yes is not needed to lose work that is already kept as a patch file. The archive is the folder of the
`guard.archive_dir` key (default `output/archive`, relative - from the project folder). A piece of work is saved when
the archive holds a file whose bytes are equal (sha256) to the patch git produces for it now:
  - a stash (`stash drop stash@{N}`): `git stash show -p --include-untracked stash@{N}`;
  - the uncommitted changes of a worktree folder (`worktree remove --force <folder>`): `git diff HEAD --binary`.
Any difference of one byte, a missing archive, an empty folder, an error of git, or untracked files in the worktree
(they are not in the patch) - not saved: the caller keeps the owner's yes. A clean worktree (no changes, no untracked
files) has nothing to save, so it is saved by definition.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

GIT_TIMEOUT = 30  # seconds per git call; a timeout is an error (fail closed)


def archive_dir(cfg) -> Path | None:
    """The archive folder of the project; None when the setting cannot be read (fail closed)."""
    try:
        return cfg.path("guard.archive_dir")
    except Exception:
        return None


def _digests(folder: Path | None) -> set[str]:
    """sha256 of every regular file under the archive folder (recursive); empty set when there is no folder."""
    if folder is None or not folder.is_dir():
        return set()
    out: set[str] = set()
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                out.add(hashlib.sha256(path.read_bytes()).hexdigest())
        except OSError:
            continue  # an unreadable file is not evidence
    return out


def _git_bytes(repo: str, *args: str) -> bytes | None:
    """Output of a git command in `repo` as bytes; None on any error."""
    try:
        done = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=GIT_TIMEOUT)
    except Exception:
        return None
    return done.stdout if done.returncode == 0 else None


def _saved(patch: bytes | None, cfg) -> bool:
    """True when the patch is not empty and an archive file has the same bytes."""
    if not patch:
        return False
    digest = hashlib.sha256(patch).hexdigest()
    return digest in _digests(archive_dir(cfg))


def stash_archived(cfg, repo: str, ref: str) -> bool:
    """True when the content of stash `ref` (stash@{N}) is saved in the archive as the same patch."""
    if not ref.startswith("stash@{") or not ref.endswith("}"):
        return False
    return _saved(_git_bytes(repo, "stash", "show", "-p", "--include-untracked", ref), cfg)


def branch_archived(cfg, repo: str, branch: str) -> bool:
    """True when the archive holds the whole change of the branch (`git diff origin/main...<branch> --binary`) as the
    same bytes. Used for `git branch -D` of a branch that is not merged into origin/main (0.10.44)."""
    if not branch or branch.startswith("-"):
        return False
    return _saved(_git_bytes(repo, "diff", f"origin/main...{branch}", "--binary", "--no-color"), cfg)


def worktree_archived(cfg, folder: str) -> bool:
    """True when the folder has no uncommitted work left out of the archive: a clean folder is saved by definition,
    a folder with changes is saved when the archive holds its `git diff HEAD --binary` as the same bytes. Untracked
    files are never in that patch, so a folder with untracked files is not saved (fail closed)."""
    untracked = _git_bytes(folder, "ls-files", "--others", "--exclude-standard", "-z")
    if untracked is None or untracked:
        return False
    patch = _git_bytes(folder, "diff", "HEAD", "--binary", "--no-color")
    if patch is None:
        return False
    if not patch:
        return True  # nothing uncommitted: nothing to save
    return _saved(patch, cfg)


def bundle_name(branch: str) -> str:
    """File name of a branch's bundle in the archive: the branch with `/` replaced by `__`, plus `.bundle`."""
    return branch.replace("/", "__") + ".bundle"


def branch_bundled(cfg, repo: str, branch: str) -> bool:
    """True when the archive holds `<branch>.bundle` (see bundle_name), `git bundle verify` passes, and the bundle's
    tip for refs/heads/<branch> is the branch's current tip. A branch that moved on after the bundle is not saved:
    the owner's yes is needed (0.10.48). Any error - False (fail closed)."""
    if not branch or branch.startswith("-") or ".." in branch.split("/"):
        return False
    folder = archive_dir(cfg)
    if folder is None:
        return False
    bundle = folder / bundle_name(branch)
    if not bundle.is_file():
        return False
    try:
        verify = subprocess.run(["git", "-C", repo, "bundle", "verify", str(bundle)], capture_output=True,
                                timeout=GIT_TIMEOUT)
        if verify.returncode != 0:
            return False
        heads = subprocess.run(["git", "-C", repo, "bundle", "list-heads", str(bundle)], capture_output=True,
                               text=True, timeout=GIT_TIMEOUT)
        tip = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}"],
                             capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except Exception:
        return False
    if heads.returncode != 0 or tip.returncode != 0:
        return False
    tip_sha = tip.stdout.strip()
    bundled = {}
    for line in heads.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2:
            bundled[parts[1]] = parts[0]
    return bool(tip_sha) and bundled.get(f"refs/heads/{branch}") == tip_sha
