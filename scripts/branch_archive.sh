#!/bin/bash
# Save a local branch as a verified git bundle in the project archive (guard.archive_dir, default output/archive),
# so that `git branch -D <branch>` needs no yes while the branch is unchanged (0.10.55).
# The bundle is `<archive>/<branch with / as __>.bundle`; the guard accepts it only when `git bundle verify` passes
# and its tip for refs/heads/<branch> is the branch's current tip. A branch that moves on needs this script again.
# Usage: bash branch_archive.sh <branch>     (run inside the project folder, or in any copy of its repository)
set -euo pipefail
BRANCH="${1:?usage: branch_archive.sh <branch>}"
case "$BRANCH" in -*|*..*) echo "refused branch name: $BRANCH"; exit 1 ;; esac
ROOT="$(git rev-parse --show-toplevel)"
git -C "$ROOT" rev-parse --verify -q "refs/heads/$BRANCH^{commit}" >/dev/null \
  || { echo "no local branch: $BRANCH"; exit 1; }
# archive folder: guard.archive_dir from .claude/orchestra.json (flat or nested key); default output/archive
ARCH_REL="$(grep -oE '"(guard\.)?archive_dir"[[:space:]]*:[[:space:]]*"[^"]*"' "$ROOT/.claude/orchestra.json" 2>/dev/null \
  | head -1 | sed -E 's/.*:[[:space:]]*"([^"]*)"$/\1/' || true)"
ARCH_REL="${ARCH_REL:-output/archive}"
case "$ARCH_REL" in /*|[A-Za-z]:*) DIR="$ARCH_REL" ;; *) DIR="$ROOT/$ARCH_REL" ;; esac
mkdir -p "$DIR"
TARGET="$DIR/${BRANCH//\//__}.bundle"
TIP="$(git -C "$ROOT" rev-parse "refs/heads/$BRANCH")"
TMP="$TARGET.tmp"
rm -f "$TMP"
git -C "$ROOT" bundle create "$TMP" "refs/heads/$BRANCH" >/dev/null
git -C "$ROOT" bundle verify "$TMP" >/dev/null || { rm -f "$TMP"; echo "bundle does not verify: $TMP"; exit 1; }
HEAD_IN="$(git -C "$ROOT" bundle list-heads "$TMP" | awk -v r="refs/heads/$BRANCH" '$2==r{print $1}')"
[ "$HEAD_IN" = "$TIP" ] || { rm -f "$TMP"; echo "bundle tip $HEAD_IN differs from branch tip $TIP"; exit 1; }
if [ -e "$TARGET" ]; then
  # an older bundle of this branch is kept under a new name, never deleted
  OLD="${TARGET%.bundle}.$(date +%Y%m%d-%H%M%S).bundle.old"
  mv "$TARGET" "$OLD"
  echo "previous bundle kept as: $OLD"
fi
mv "$TMP" "$TARGET"
echo "saved: $TARGET"
echo "tip: $TIP  bytes: $(wc -c < "$TARGET" | tr -d ' ')"
echo "now: git branch -D $BRANCH needs no yes while the branch stays at this tip"
