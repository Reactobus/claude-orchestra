#!/usr/bin/env bash
# The agent's test artifacts (hooks/impl/artifacts.py, 0.10.42): record what the agent created, remove it after the merge.
# Usage: artifacts.sh add <path> --task N [--agent NAME]
#        artifacts.sh clean --task N [--dry-run]   (removes only unreferenced artifacts of the task)
#        artifacts.sh list
# Interpreter: ORCHESTRA_PYTHON (owner's setting) -> py -> python3 -> python (as in hooks/run.sh; the project .venv is not used).
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=""
if [[ -n "${ORCHESTRA_PYTHON:-}" ]]; then PY="$ORCHESTRA_PYTHON"; fi
# A candidate counts only if it really runs (a Microsoft Store stub named python3 is on PATH and exits 49).
if [[ -z "$PY" ]]; then for cand in py python3 python; do "$cand" -c 'import sys' >/dev/null 2>&1 && { PY="$cand"; break; }; done; fi
[[ -z "$PY" ]] && { echo "artifacts.sh: no Python found" >&2; exit 2; }
exec "$PY" "$HERE/../hooks/impl/artifacts.py" "$@"
