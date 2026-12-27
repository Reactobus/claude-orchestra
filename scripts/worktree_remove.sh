#!/bin/bash
# Remove a working copy (0.10.63, task 676). Order:
#  00. (0.10.65) the folder must be a worktree of the main copy and not the main copy itself: else exit 5, nothing touched
#  0. a live copy (a file changed within guard.live_copy_minutes) is refused (exit 4): nothing is touched (0.10.63)
#  1. the copy's work is saved in guard.archive_dir: the tracked patch, the untracked files (tar) and a manifest with
#     the sha256 of every file (archive_evidence.py save). Refused - the copy is kept (exit 2);
#  2. the copy's `.tools`: a link (junction or symlink) is removed as a link. A real folder is removed (0.10.65) only
#     when every file of it has the same sha256 as a file of the main copy's `.tools` (any path) or is archived first
#     with a manifest (archive_evidence.py tools); a link inside it, a refusal or an error - exit 3, nothing removed;
#  3. `git worktree remove` - with --force only when the copy has changes, and only after the archive check passed;
#  4. the main copy's `.tools` check (the project's scripts/check_tools.py, if present).
# Usage: bash worktree_remove.sh <path to the copy>   (main copy: CLAUDE_PROJECT_DIR or LQ_MAIN)
set -euo pipefail
COPY="${1:?path to the working copy required}"
MAIN="${LQ_MAIN:-${CLAUDE_PROJECT_DIR:?set CLAUDE_PROJECT_DIR or LQ_MAIN to the main copy folder}}"
PY="${LQ_PYTHON:-$MAIN/.venv/Scripts/python.exe}"
[ -x "$PY" ] || PY="python"
HERE="$(cd "$(dirname "$0")" && pwd)"
IMPL="$HERE/../hooks/impl"
[ -d "$COPY" ] || { echo "no such copy: $COPY"; exit 1; }

# 00. (0.10.65) the folder must be a working copy of the main copy: not the main copy itself (any real path, case or
#     slashes), not nested, listed by `git worktree list` (the main copy is its first entry). Otherwise exit 5 before
#     any other step: nothing is archived, nothing is removed
if ! "$PY" "$IMPL/archive_evidence.py" copy-ok "$COPY" "$MAIN"; then
  echo "not removed: $COPY is not a working copy of the main copy $MAIN (exit 5)"
  exit 5
fi

# 0. a live copy (a file changed within guard.live_copy_minutes) may belong to a running agent: refused, nothing touched.
#    The hook sees only this script's command, not the `--force` inside it, so the rule is checked here (0.10.63).
if ! "$PY" "$IMPL/archive_evidence.py" live "$COPY" "$MAIN"; then
  echo "the copy is live - leaving it alone: $COPY"
  exit 4
fi

# 1. archive first: a refusal here keeps everything as it is
if ! "$PY" "$IMPL/archive_evidence.py" save "$COPY" "$MAIN"; then
  echo "the copy is not archived - leaving it alone: $COPY"
  exit 2
fi

# 2. .tools: a link is removed as a link; a real folder goes through archive_evidence.py tools (0.10.65)
if [ -e "$COPY/.tools" ] || [ -L "$COPY/.tools" ]; then
  WIN_LINK="$(cygpath -w "$COPY/.tools")"
  KIND="$(powershell -NoProfile -Command "\$i = Get-Item -LiteralPath '$WIN_LINK' -Force; if (\$i.Attributes -band [IO.FileAttributes]::ReparsePoint) { 'link' } else { 'folder' }" | tr -d '\r')"
  if [ "$KIND" = "link" ]; then
    # Directory.Delete without recursion on a junction removes only the link, not the target
    powershell -NoProfile -Command "[IO.Directory]::Delete('$WIN_LINK')"
  else
    # 0.10.65: a real folder is removed only when every file is matched in the main copy's .tools (sha256) or
    # archived first with a manifest; any other case - refused (exit 3) and nothing is removed
    RC=0
    "$PY" "$IMPL/archive_evidence.py" tools "$COPY" "$MAIN" || RC=$?
    if [ "$RC" -ne 0 ]; then
      echo ".tools in $COPY is a real folder that is not verified - the copy is kept (exit 3)"
      exit 3
    fi
  fi
fi
if [ -e "$COPY/.tools" ] || [ -L "$COPY/.tools" ]; then
  echo "the .tools link is still in $COPY - leaving the copy alone"
  exit 1
fi

# 3. git worktree remove; --force only for a copy with changes (the archive check above has passed)
if [ -n "$(git -C "$COPY" status --porcelain)" ]; then
  git -C "$MAIN" worktree remove --force "$COPY"
else
  git -C "$MAIN" worktree remove "$COPY"
fi
if [ -f "$MAIN/scripts/check_tools.py" ]; then "$PY" "$MAIN/scripts/check_tools.py" "$MAIN"; fi
