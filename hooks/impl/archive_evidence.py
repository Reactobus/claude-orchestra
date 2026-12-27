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
import os
import re
import shutil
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


def branch_archived(cfg, repo: str, branch: str, refs: tuple[str, ...] = ("origin/main",)) -> bool:
    """True when the archive holds the whole change of the branch (`git diff <ref>...<branch> --binary`, for each ref:
    origin/main and the work branch, 0.10.66) as the same bytes. Used for `git branch -D` of a branch that is not
    merged into the refs (0.10.44)."""
    if not branch or branch.startswith("-"):
        return False
    return any(_saved(_git_bytes(repo, "diff", f"{ref}...{branch}", "--binary", "--no-color"), cfg) for ref in refs)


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


TOOLS_LIMIT_ENV = "ARCHIVE_TOOLS_MAX_MB"  # 0.10.65: environment setting, the total of archived .tools files in MB
DEFAULT_TOOLS_MAX_MB = 500
FILE_ATTRIBUTE_REPARSE_POINT = 0x400  # Windows: a junction or a symlink


def _is_link(path: str) -> bool:
    """True for a symlink or a junction (reparse point). Any error - True (fail closed)."""
    try:
        if os.path.islink(path):
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):
            return True
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return True
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def _tree(root: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Regular files under root as (relative name with `/`, full path), and the relative names of the links found
    inside. A link is never followed: it is only reported."""
    files: list[tuple[str, str]] = []
    links: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        keep: list[str] = []
        for name in dirnames:
            full = os.path.join(dirpath, name)
            if _is_link(full):
                links.append(os.path.relpath(full, root).replace("\\", "/"))
            else:
                keep.append(name)
        dirnames[:] = keep
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            if _is_link(full):
                links.append(rel)
            else:
                files.append((rel, full))
    return files, links


def _tools_limit_mb() -> float:
    """The limit from the environment; an unreadable value raises ValueError (the caller refuses)."""
    raw = os.environ.get(TOOLS_LIMIT_ENV, "").strip()
    if not raw:
        return float(DEFAULT_TOOLS_MAX_MB)
    value = float(raw)
    if value < 0:
        raise ValueError(f"{TOOLS_LIMIT_ENV} must not be negative: {raw}")
    return value


def _norm(path: str) -> str:
    """Real path with case and slashes normalized (Windows: case-insensitive, one slash kind). For comparisons only."""
    return os.path.normcase(os.path.realpath(path))


def _worktrees(main_folder: str) -> list[str] | None:
    """Normalized paths of the worktrees of the main copy, the main copy itself first; None on any git error."""
    raw = _git_bytes(main_folder, "worktree", "list", "--porcelain")
    if raw is None:
        return None
    lines = raw.decode("utf-8", "replace").splitlines()
    return [_norm(line[len("worktree "):]) for line in lines if line.startswith("worktree ")]


def copy_refusal(copy_folder: str, main_folder: str) -> str | None:
    """0.10.65 (task 676, review): the reason the folder must not be removed as a working copy of the main copy, or None.
    Refused: the same folder as the main copy (real path, case and slashes ignored), one inside the other, a folder that
    is not a worktree of the main copy (`git worktree list`; the main copy is its first entry and is never removed), and
    a `.tools` of the copy that is the same folder as the main copy's `.tools` (a link either way)."""
    if not os.path.isdir(copy_folder) or not os.path.isdir(main_folder):
        return "the copy or the main folder is missing"
    try:
        if os.path.samefile(copy_folder, main_folder):
            return "the folder is the main copy"
    except OSError:
        return "cannot compare the folder with the main copy"
    copy_n, main_n = _norm(copy_folder), _norm(main_folder)
    if copy_n == main_n:
        return "the folder is the main copy"
    if copy_n.startswith(main_n.rstrip(os.sep) + os.sep) or main_n.startswith(copy_n.rstrip(os.sep) + os.sep):
        return "one folder is inside the other"
    trees = _worktrees(main_folder)
    if trees is None:
        return "git worktree list failed"
    if not trees or trees[0] != main_n:
        return "the main folder is not the first entry of its own git worktree list"
    if copy_n not in trees[1:]:
        return "the folder is not a working copy of the main copy (not in git worktree list)"
    copy_tools, main_tools = os.path.join(copy_folder, ".tools"), os.path.join(main_folder, ".tools")
    # a copy's `.tools` that is a link is removed as a link (the target stays), so only a real folder is refused here
    if os.path.lexists(copy_tools) and not _is_link(copy_tools) and os.path.lexists(main_tools):
        try:
            if os.path.samefile(copy_tools, main_tools) or _norm(copy_tools) == _norm(main_tools):
                return ".tools of the copy and of the main copy are the same folder"
        except OSError:
            return "cannot compare the two .tools folders"
    return None


def _main_twin(source: str, candidates: list[str]) -> str | None:
    """A file of the main copy with the same bytes that is NOT the same physical file as the source. A hard link of
    the copy's file does not count: removing the copy's .tools would not keep the bytes, so it is archived (0.10.65)."""
    for cand in candidates:
        try:
            if not os.path.samefile(source, cand):
                return cand
        except OSError:
            continue
    return None


def save_tools(cfg, copy_folder: str, main_folder: str) -> tuple[bool, str]:
    """0.10.65 (task 676, part 3): a real `.tools` folder of a working copy is removed only when every file of it is
    already in the main copy's `.tools` (same sha256 under any path), or is archived first. Missing files go to
    `<archive>/<stamp>-<copy>.tools/` and a manifest `<stamp>-<copy>.tools.manifest.json` lists path, size and sha256
    of each; every archived copy is checked by sha256 before the folder is removed. Refused (False, text) - and
    nothing is removed - for a link inside the folder, a secret-like name, a total above ARCHIVE_TOOLS_MAX_MB
    (default 500), or any error. Files of the main copy are only read."""
    refusal = copy_refusal(copy_folder, main_folder)
    if refusal:
        return False, f"{refusal}: nothing removed"
    copy_tools = os.path.join(copy_folder, ".tools")
    main_tools = os.path.join(main_folder, ".tools")
    if _is_link(copy_tools) or not os.path.isdir(copy_tools):
        return False, ".tools is not a real folder: this path does not handle it, nothing removed"
    try:
        limit_mb = _tools_limit_mb()
    except ValueError as exc:
        return False, f"{exc}: nothing removed"
    files, links = _tree(copy_tools)
    if links:
        return False, "linked entries inside .tools (not followed, not removed): " + ", ".join(links)
    store = archive_dir(cfg)
    if store is None:
        return False, "guard.archive_dir cannot be read: nothing removed"
    try:
        source = [(rel, full, _sha_file(Path(full)), os.path.getsize(full)) for rel, full in files]
        wanted = {size for _, _, _, size in source}
        have: dict[str, list[str]] = {}  # sha256 -> files of the main copy's .tools with the same bytes
        if os.path.isdir(main_tools):
            for _rel, full in _tree(main_tools)[0]:
                try:
                    if os.path.getsize(full) in wanted:
                        have.setdefault(_sha_file(Path(full)), []).append(full)
                except OSError:
                    continue  # an unreadable file of the main copy is not evidence
    except OSError as exc:
        return False, f"cannot read the files of .tools ({exc}): nothing removed"
    matched, missing = [], []
    for rel, full, digest, size in source:
        twin = _main_twin(full, have.get(digest, []))
        if twin is None:
            missing.append((rel, full, digest, size))
        else:
            matched.append((rel, digest, os.path.relpath(twin, main_tools).replace("\\", "/")))
    for rel, _, _, _ in missing:
        if _secret_like(rel):
            return False, f".tools file {rel} has a secret-like or profile name: not archived, nothing removed"
    total = sum(size for _, _, _, size in missing)
    if total > limit_mb * 1024 * 1024:
        names = ", ".join(rel for rel, _, _, _ in missing)
        return False, (f"files missing from the main copy take {total / 1048576:.1f} MB, above {TOOLS_LIMIT_ENV} = "
                       f"{limit_mb:g}: nothing removed. Missing: {names}")
    lines = [f"matched in the main copy (same sha256): {len(matched)} files"]
    lines += [f"  {rel} = {main_rel}" for rel, _, main_rel in matched]
    if missing:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(copy_folder).name) + "-" + stamp
        vault = store / (base + ".tools")
        manifest_path = store / (base + ".tools" + MANIFEST_SUFFIX)
        records: list[dict] = []
        try:
            store.mkdir(parents=True, exist_ok=True)
            for rel, full, digest, size in missing:
                dest = vault / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(full, "rb") as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                if _sha_file(dest) != digest:
                    return False, f"copy of {rel} differs from the source by sha256: nothing removed"
                records.append({"path": rel, "size": size, "sha256": digest})
            manifest = {"folder": copy_tools, "archive_folder": vault.name, "matched": [
                {"path": rel, "sha256": digest, "main_path": main_rel} for rel, digest, main_rel in matched],
                "archived": records}
            with manifest_path.open("x", encoding="utf-8") as handle:
                json.dump(manifest, handle, ensure_ascii=False, indent=1)
        except OSError as exc:
            return False, f"archive write failed ({exc}): nothing removed"
        lines.append(f"archived in {vault} ({len(missing)} files, {total} bytes), manifest {manifest_path}")
        lines += [f"  archived {rel} ({size} bytes)" for rel, _, _, size in missing]
    try:
        shutil.rmtree(copy_tools)
    except OSError as exc:
        return False, f"removal of .tools failed ({exc}): the rest is kept, archived files are in {store}"
    if os.path.lexists(copy_tools):
        return False, ".tools is still there after the removal: the copy is kept"
    lines.append(f".tools removed from {copy_folder}")
    return True, "\n".join(lines)


def _cli(argv: list[str]) -> int:
    """`archive_evidence.py save|check|live <folder> <main folder>` (used by scripts/worktree_remove.sh).
    tools <copy folder> <main folder> (0.10.65): exit 0 - the real .tools folder is verified and removed; 3 - refused.
    save, check: exit 0 - saved; 2 - not saved. live: exit 0 - not live (the copy may go); 4 - live, refuse (0.10.63,
    task 676: the same worktree_live rule as the hook, guard.live_copy_minutes)."""
    import config  # noqa: E402  (only the CLI needs it)
    if len(argv) != 3 or argv[0] not in ("save", "check", "live", "tools", "copy-ok"):
        print("usage: archive_evidence.py save|check|live|tools|copy-ok <folder> <main folder>", file=sys.stderr)
        return 2
    if argv[0] == "copy-ok":  # 0.10.65: exit 0 - a working copy of the main copy; 5 - refused, nothing touched
        why = copy_refusal(argv[1], argv[2])
        print("working copy: ok" if why is None else "refused: " + why)
        return 0 if why is None else 5
    cfg = config.load(Path(argv[2]))
    if argv[0] == "tools":
        ok, text = save_tools(cfg, argv[1], argv[2])
        print(text)
        return 0 if ok else 3
    if argv[0] == "live":
        import guard  # noqa: E402  (the rule lives in guard.py; imported here, not at module load: guard imports this module)
        why = guard.worktree_live(argv[1], cfg.get("guard.live_copy_minutes"), refs=config.merge_bases(cfg))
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
