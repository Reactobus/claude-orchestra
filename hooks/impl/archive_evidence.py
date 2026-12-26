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
import json
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

GIT_TIMEOUT = 30  # seconds per git call; a timeout is an error (fail closed)
MANIFEST_SUFFIX = ".manifest.json"
DEFAULT_MAX_MB = 200  # guard.archive_max_mb default: the untracked files of one copy above this are not archived
# 0.10.63: names that are never copied into the archive (secrets, tokens, browser profiles and their cookies)
SECRET_LIKE = re.compile(r"(?i)(secret|token|password|passwd|credential|cookie|\.env|\.pem|\.key\b|private|"
                         r"profile|default|user data|local storage|login)")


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


def page_check_profile(name: str) -> bool:
    """0.10.64 (task 676): a browser profile of the page check, `page-check-<id>/Default/...`, inside the copy's
    `output/` or a folder named by a flag (`--port`). It is the agent's own test profile, not the owner's secret:
    it is not archived and goes with the copy (the removal is written to the journal by the script)."""
    parts = name.replace("\\", "/").split("/")
    if len(parts) < 3 or parts[0] not in ("output", "--port"):
        return False
    folders = [p.lower() for p in parts[:-1]]
    return any(p.startswith("page-check") for p in folders) and "default" in folders


def _untracked(folder: str) -> list[str] | None:
    """Untracked, not ignored files of the folder (relative names) without the page-check profiles (0.10.64);
    None on any error (fail closed)."""
    raw = _git_bytes(folder, "ls-files", "--others", "--exclude-standard", "-z")
    if raw is None:
        return None
    try:
        return [n.decode("utf-8") for n in raw.split(b"\0") if n and not page_check_profile(n.decode("utf-8"))]
    except UnicodeDecodeError:
        return None


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _manifests(folder: Path) -> list[dict]:
    out: list[dict] = []
    for path in folder.glob("*" + MANIFEST_SUFFIX):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def worktree_archived(cfg, folder: str) -> bool:
    """True when the folder has no uncommitted work left out of the archive. A clean folder is saved by definition.
    Tracked changes: the archive holds their `git diff HEAD --binary` as the same bytes. Untracked files (0.10.63,
    task 676): a manifest in the archive names the same patch, and every untracked file of the folder is listed in it
    with the same sha256, and the manifest's tar file has its recorded sha256. Any other case - not saved (fail closed)."""
    untracked = _untracked(folder)
    if untracked is None:
        return False
    patch = _git_bytes(folder, "diff", "HEAD", "--binary", "--no-color")
    if patch is None:
        return False
    if not patch and not untracked:
        return True  # nothing uncommitted: nothing to save
    if patch and not _saved(patch, cfg):
        return False
    if not untracked:
        return True
    store = archive_dir(cfg)
    if store is None or not store.is_dir():
        return False
    digest = hashlib.sha256(patch).hexdigest()
    for manifest in _manifests(store):
        files = manifest.get("files")
        tar_name = manifest.get("tar")
        if manifest.get("patch_sha256") != digest or not isinstance(files, dict) or not isinstance(tar_name, str):
            continue
        if not all(name in files for name in untracked):
            continue
        try:
            if any(_sha_file(Path(folder) / name) != files[name] for name in untracked):
                continue
            tar = store / tar_name
            if tar.parent != store or not tar.is_file() or _sha_file(tar) != manifest.get("tar_sha256"):
                continue
        except OSError:
            continue
        return True
    return False


def _secret_like(name: str) -> bool:
    return SECRET_LIKE.search(name) is not None


def save_worktree(cfg, folder: str) -> tuple[bool, str]:
    """0.10.63 (task 676): write the archive of a folder before `git worktree remove --force`: the tracked patch
    (`<name>-<stamp>.patch`), the untracked files (`<name>-<stamp>.tar`) and the manifest (`<name>-<stamp>.manifest.json`,
    sha256 of every file). Refused (False, reason) for a secret-like or browser-profile name, for a total above
    guard.archive_max_mb, or on any error. Returns True only when worktree_archived confirms the result."""
    untracked = _untracked(folder)
    if untracked is None:
        return False, "git ls-files failed: the folder is not saved"
    store = archive_dir(cfg)
    if store is None:
        return False, "guard.archive_dir cannot be read: the folder is not saved"
    for name in untracked:
        if _secret_like(name):
            return False, f"untracked file {name} has a secret-like or profile name: not archived, the owner decides"
    total = sum((Path(folder) / name).stat().st_size for name in untracked if (Path(folder) / name).is_file())
    limit_mb = float(cfg.get("guard.archive_max_mb") or DEFAULT_MAX_MB)
    if total > limit_mb * 1024 * 1024:
        return False, (f"untracked files take {total / 1048576:.1f} MB, above guard.archive_max_mb = {limit_mb:g}: "
                       "not archived; raise the limit or keep the copy")
    patch = _git_bytes(folder, "diff", "HEAD", "--binary", "--no-color")
    if patch is None:
        return False, "git diff failed: the folder is not saved"
    if not patch and not untracked:
        return True, "clean copy: nothing to save" + _profiles_note(folder)
    store.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(folder).name) + "-" + stamp
    try:
        if patch:
            with (store / (base + ".patch")).open("xb") as handle:
                handle.write(patch)
        files: dict[str, str] = {}
        tar_name = base + ".tar"
        if untracked:
            for name in untracked:
                files[name] = _sha_file(Path(folder) / name)
            with (store / tar_name).open("xb") as raw, tarfile.open(fileobj=raw, mode="w") as tar:
                for name in untracked:
                    tar.add(str(Path(folder) / name), arcname=name, recursive=False)
        manifest = {"folder": folder, "patch_sha256": hashlib.sha256(patch).hexdigest(), "files": files,
                    "tar": tar_name if untracked else "", "tar_sha256": _sha_file(store / tar_name) if untracked else ""}
        with (store / (base + MANIFEST_SUFFIX)).open("x", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=1)
    except OSError as exc:
        return False, f"archive write failed: {exc}"
    if not worktree_archived(cfg, folder):
        return False, "archive written but not confirmed by the check: the folder is kept"
    return True, (f"saved: {len(untracked)} untracked files, patch {len(patch)} bytes, manifest {base}{MANIFEST_SUFFIX}"
                  + _profiles_note(folder))


def _profiles_note(folder: str) -> str:
    """0.10.64: the page-check profiles that are not archived and go with the copy (journal line of the script)."""
    raw = _git_bytes(folder, "ls-files", "--others", "--exclude-standard", "-z") or b""
    names = [n.decode("utf-8", "replace") for n in raw.split(b"\0") if n]
    profiles = [n for n in names if page_check_profile(n)]
    if not profiles:
        return ""
    return f"; page-check profiles not archived, removed with the copy: {len(profiles)} files"


def _cli(argv: list[str]) -> int:
    """`archive_evidence.py save|check|live <folder> <main folder>` (used by scripts/worktree_remove.sh).
    save, check: exit 0 - saved; 2 - not saved. live: exit 0 - not live (the copy may go); 4 - live, refuse (0.10.63,
    task 676: the same worktree_live rule as the hook, guard.live_copy_minutes)."""
    import config  # noqa: E402  (only the CLI needs it)
    if len(argv) != 3 or argv[0] not in ("save", "check", "live"):
        print("usage: archive_evidence.py save|check|live <folder> <main folder>", file=sys.stderr)
        return 2
    cfg = config.load(Path(argv[2]))
    if argv[0] == "live":
        import guard  # noqa: E402  (the rule lives in guard.py; imported here, not at module load: guard imports this module)
        why = guard.worktree_live(argv[1], cfg.get("guard.live_copy_minutes"))
        if why is None:
            print("not live")
            return 0
        print("live copy: " + why)
        return 4
    if argv[0] == "check":
        ok, text = worktree_archived(cfg, argv[1]), "check"
    else:
        ok, text = save_worktree(cfg, argv[1])
    print(text)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))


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
