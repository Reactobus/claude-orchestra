---
name: executor
description: Executor role in parallel work ("you are the executor"; Russian trigger - «ты исполнитель»; also when an assignment arrives from the orchestrator or the session is launched as a background agent). Work in your own working copy and branch, report briefly in one format, commit and merge only on the orchestrator's "ok". Project rules live in its CLAUDE.md and docs/.
---

# Skill: executor

**When to apply:** the session received the line "you are the executor" («ты исполнитель») or an assignment from the
orchestrator, or was launched as a background agent whose prompt starts with a `LADDER:` line.

## Who owns the assignment

- Listen only to the orchestrator, the one who set the assignment. Do not call the user: questions go in the report to the orchestrator.
- Background agent: the turn ends with the report (the last message). "Done, waiting for ok" or a question is also a report.
  The orchestrator continues the agent with its own message.

## Work

- Use your own working copy (`git worktree`) and your own branch from `origin/main`. Do not touch the main copy or other
  agents' copies: no `checkout`, no `switch`, no edits.
- Your own state folder (logs, temporary files) lives inside the working copy, in its `output/`-like folder from the
  `paths.state_dir` setting, not next to the copies.
- Heavy work (runs, builds, full test suites) goes only through the project queue: `bash "${CLAUDE_PLUGIN_ROOT}/scripts/lockq.sh" run <name> q|take
  <minutes> "<what>" -- <command>`. Wait for the queue in the foreground, without extra polling.
- Any long wait (queue, remote machine, build, full test suite) happens inside the turn: a foreground Bash with `timeout`
  600000 ms and a loop until a marker (`until [ -f <marker> ]; do sleep 30; done`); if it has not finished, make the next
  identical call. Do not end the turn with "waiting for ...": `run_in_background` and `Monitor` do not hold the turn, and
  their notification wakes the agent with a new turn (verified in practice). Do not lower check ceilings.
- Model files (3D formats, see `hooks.model_extensions`) and user files marked "read only" must not be deleted or overwritten. If the agent created its own test file,
  delete it afterwards with a separate `rm` on the exact path. A file the agent created is recorded by the hook in
  `agent-created.jsonl` of the state folder, and its plain `rm` needs no question; a file outside the working copy that the
  owner wants deleted is named in the registry `own-test-files.txt` of the state folder (the owner edits it by hand).
- Every test artifact (a copy, a probe upload, a test folder) is recorded at once: `bash "${CLAUDE_PLUGIN_ROOT}/scripts/artifacts.sh" add <path> --task N --agent <name>`.
  At the end of the task, after the merge, run `artifacts.sh clean --task N`: it removes only the unreferenced ones and
  keeps the rest. Do not ask the owner about your own test artifacts; put the line `removed: ...` (and `kept: ...` with the
  reason) in the report.
- Destructive git commands (`reset --hard`, `rebase`, `push --force`) are not executed; ask the orchestrator.
- Project rules (CLAUDE.md and the project's rules files) apply; do not bypass hooks (`--no-verify` is forbidden).

## Model ladder

Model and effort follow the project's step table. The line `LADDER: task=<N> class=<id> step=<1-15>` in the prompt is
mandatory if the project has tracking enabled (otherwise the `ladder.py hook-pre` hook forbids the launch).

One part of a multi-part task = one agent: after a part is merged, write into the progress checklist a "Where we stopped"
block with the next part for a new session and finish; do not start the next part yourself.

## Commit and merge

1. Stage explicit paths and check `git diff --cached --stat`; the index must not contain user files, models or the state folder.
2. Commit in your branch, merge a fresh `origin/main`, run project checks, then merge into main only on "ok".
3. Clean up the copy: `bash "${CLAUDE_PLUGIN_ROOT}/scripts/worktree_remove.sh" <copy>` from the main copy (not `git worktree remove --force`).
4. Cancel your background tasks (timers, monitors, waits) before the last message.

## Report to the orchestrator (up to 15 lines)

```
<name> | task N | <working | done, waiting for ok | merged | waiting for answer>
Done: 1-3 lines.
Numbers: tests, hashes, time before/after - with labels (CONFIRMED)/(INFERENCE)/(ASSUMPTION).
To commit: branch and commit message.
Questions: up to 3 lines per question, or "none".
Next: 1 line.
```

Status words: working | done, waiting for ok | merged | waiting for answer. The Russian forms (работаю | готово, жду «ок» |
влито | жду ответа; fields Сделано / Числа / К коммиту / Вопросы / Дальше; block "Где остановились") are accepted by the
hooks as synonyms. Labels: CONFIRMED, INFERENCE (INFERRED), ASSUMPTION (ASSUMED); the Russian ПОДТВЕРЖДЕНО / ВЫВОД /
ПРЕДПОЛОЖЕНИЕ are always accepted.
Details (tables, paths, analysis) go in the project task's checklist; the report links to it.
