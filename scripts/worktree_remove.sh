#!/bin/bash
# Remove a working copy (0.10.63, task 676). Order:
#  0. a live copy (a file changed within guard.live_copy_minutes) is refused (exit 4): nothing is touched (0.10.63)
#  1. the copy's work is saved in guard.archive_dir: the tracked patch, the untracked files (tar) and a manifest with
#     the sha256 of every file (archive_evidence.py save). Refused - the copy is kept (exit 2);
#  2. the copy's `.tools` is removed only when it is a link (junction or symlink). A real folder with files is never
#     removed here: the script refuses (exit 3), the owner decides (0.10.63);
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

# 2. .tools: only a link is removed
if [ -e "$COPY/.tools" ] || [ -L "$COPY/.tools" ]; then
  WIN_LINK="$(cygpath -w "$COPY/.tools")"
  KIND="$(powershell -NoProfile -Command "\$i = Get-Item -LiteralPath '$WIN_LINK' -Force; if (\$i.Attributes -band [IO.FileAttributes]::ReparsePoint) { 'link' } else { 'folder' }" | tr -d '\r')"
  if [ "$KIND" != "link" ]; then
    echo ".tools in $COPY is a real folder, not a link: it is not removed by this script - the owner decides"
    exit 3
  fi
  # Directory.Delete without recursion on a junction removes only the link, not the target
  powershell -NoProfile -Command "[IO.Directory]::Delete('$WIN_LINK')"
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
