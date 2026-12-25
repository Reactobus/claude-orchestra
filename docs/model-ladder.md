# Executor model ladder

When to read: the orchestrator reads this before choosing the model and effort of any executor, and after accepting
every task.

Principle of least effort. A task starts on the cheapest step. The orchestrator accepts the work, notices failure
itself, records it, and raises the step. Steps are every model at every effort, and repeats are allowed: the goal is
to learn precisely which model handles which class of task.

Every attempt is data for tables and charts: which model handles which task class, how many errors, how much it
thinks, how many tokens it spends. The log is not a table in this document but the files under `docs/ladder/`
(below).

## Steps

| # | Model | Effort |
|---|-------|--------|
| 1 | Haiku | low |
| 2 | Haiku | medium |
| 3 | Haiku | high |
| 4 | Haiku | xhigh |
| 5 | Haiku | max |
| 6 | Sonnet | low |
| 7 | Sonnet | medium |
| 8 | Sonnet | high |
| 9 | Sonnet | xhigh |
| 10 | Sonnet | max |
| 11 | Opus | low |
| 12 | Opus | medium |
| 13 | Opus | high |
| 14 | Opus | xhigh |
| 15 | Opus | max |

Exception: a class where an error is expensive and visible only late (for example the core quality rules of the
product) can be given a minimum step with `ladder.min_level` in `.claude/orchestra.json`, e.g.
`{"critical-class": 13}`. The `ladder.py hook-pre` hook refuses to launch an executor of such a class below that step.

Starting step of a class: `ladder.class_start` maps a class to the step where its tasks start, e.g.
`{"port-class": 2}`. A class missing from the map starts at step 1 (since 0.10.62). A launch above that step is allowed only with one of two things:

- `prev=<attempt-id>` of an earlier attempt of the same class whose outcome is `escalated` (the new step may be higher
  than that attempt's step). An attempt with outcome `accepted`, another class, or an unknown id is refused.
- a line `LADDER-OVERRIDE: <reason>`, the reason 20 characters or longer, written by the OWNER in their own message in
  the chat (a line in the agent's task prompt does not count). The reason is written to the attempt record
  in the field `override` and printed by `ladder.py report` as `override: ...`.

A launch below the starting step is never refused. The hook denies a launch above the start with a message that names
both ways out.

Which agents are checked: `hook-pre` checks every background agent, whatever its `subagent_type`. An agent is background
unless its `run_in_background` is exactly `false`; a missing key counts as background (Claude Code does not send the key
in the PreToolUse input in every session). The type `fork` is never checked (kept for compatibility).

`ladder.exempt_agent_types` lists the types the hook skips (they are launched without a LADDER line). The plugin default
is the built-in helpers: `["Explore", "Plan", "claude-code-guide", "statusline-setup", "web-fetch"]`.
Since 0.10.47 the exemption holds only while the prompt names no task: a prompt with a task number (`ladder.task_ref_regex`,
default `task`, `задача` or `задачи` followed by a number of 2+ digits) or with a `LADDER:` line is checked, so it needs the
LADDER line and the allowed step. `fork` is always exempt; a foreground launch is never checked. A project list in
`.claude/orchestra.json` replaces the default, it does not extend it, so a project that exempts its own helper types
repeats the built-in ones it wants to keep (see `templates/orchestra.json.example`).

## When the orchestrator raises the step

By itself, without asking the owner, to the next step in the table, closing the attempt (below):

1. More than 3 rounds of "edit - test - red" in one place.
2. The report says "done", but the orchestrator's check finds red tests, a skipped item of the assignment, or a wrong
   conclusion.
3. Two or more process violations in one task: editing a file from a script, bypassing a hook, merging on top of a
   stale main, working in the main copy.
4. A regression in main after a merge.
5. The agent clearly cannot cope: goes in circles, asks for hints on obvious things, takes more than twice the time
   of a comparable task on a higher step.

Choosing between options (the starting step of a class, splitting a task into steps in the assignment, and so on) is
done by two numbers per task before acceptance, counting all attempts including failed ones: money (tokens of every
attempt at the price of its model) and time (`wall_ms`). Suggested thresholds: an option that is at least 30% cheaper
and at most 25% slower wins; if it is cheaper by less than 15%, take the faster one; in between, take the faster one
if the time difference is over 30 minutes per task. Compare on at least 2 tasks per option and record the numbers and
verdict as a line in the class table.

On a raise, the same agent gets a continuation if what it did is usable; otherwise the new step starts from a clean
copy and the failed branch stays in the log as evidence. The starting step of a new task is 1 (except for the
exception above); when three identical outcomes accumulate for a class, raise the class's starting step and record the
decision.

## Log: `docs/ladder/`

| File | Contents |
|------|----------|
| `<state_dir>/ladder/attempts.jsonl` (outside git) | live data: one JSON line per attempt (one attempt = one executor launch on one step) |
| `<state_dir>/ladder/baseline.jsonl` (outside git) | live data: tasks done before the ladder was introduced, for comparison |
| `docs/ladder/attempts.jsonl`, `docs/ladder/baseline.jsonl` (in git) | snapshot of the live files for a commit; updated only by the `snapshot` command |
| the file named in `ladder.classes_file` (your project, in git) | task classes (`class`): id and definition; rules, not data; a new class is a new line there |

The live files change on every agent launch and every orchestrator turn, so they stay out of git: the `hook-post` and
`hook-stop` hooks write only under `<state_dir>/ladder/` and never touch `docs/`.

Schema 1 (field `schema` = 1): `attempt` (agent id), `task`, `class`, `step` (1-15), `model`, `effort`,
`prev_attempt` (on a raise), `started`, `ended`, `outcome` (running | accepted | escalated | abandoned),
`escalate_reason` (criterion 1-5 and text), `rounds_red`, `violations` (`{kind, note}`; kind: script-edit,
hook-bypass, stale-main, main-copy, false-done, other), `orchestrator_findings`, `questions`, `tests`
(`{passed, failed}`), `notes`, `economy` (one or two sentences: where the attempt spent more than needed and what the
fix is, or "nothing extra: <why>"; mandatory on `close`), `checks` (`{requirement, evidence}` pairs from `close --check`;
required for `accepted`), `auto`.

`auto` is filled by the collector from the agent's transcript: `input_tokens`, `cache_read_tokens`,
`cache_creation_tokens`, `output_tokens`, `thinking_tokens`, `api_calls`, `tool_calls`, `tool_errors`, `hook_blocks`,
`wall_ms`, `resumes`, `peak_context_tokens` (the maximum, over API calls, of input plus cache read plus cache write of
one call, that is the agent's context size at its peak; `report` flags "context bloated" if the peak exceeds
`ladder.context_warn_tokens`, default 300000), `first_call_tokens` (request size of the first API call),
`calls_under_100k` (number of calls with a request under 100,000 tokens), `calls_under_100k_share` (their share of
`api_calls`, to 0.01), `avg_context_tokens` (mean request size over calls, integer). The newer fields are computed only
for attempts closed after they were introduced (empty in csv for older ones; no backfill). `auto` is never written by
hand. Messages are counted by unique message id (streaming writes one message over several lines). An unknown field is
`null`, not 0: "no data" differs from zero.

Tool: `hooks/impl/ladder.py` (run with `bash hooks/run.sh ladder.py <command>`):

- `start --attempt ID --task N --class C --step S --model M --effort E [--prev ID]` - writes a `running` record;
- `close ID --outcome accepted|escalated|abandoned [--rounds N] [--violation kind:note]... [--findings N]
  [--questions N] [--tests P/F] [--reason TEXT] --economy TEXT [--check "<requirement> => <evidence>"]...` - the outcome plus `auto` collection (`escalated`
  needs `--reason`; `--economy` is mandatory, `close` refuses without it or if it is shorter than 15 characters;
  `accepted` needs one `--check` per owner request of the task, at least one; the evidence is what the orchestrator saw
  itself, at least 15 characters, not an empty word; stored as `checks`, see `ladder.accept_checks`);
- `collect [ID | --all-running | --all] [--file F]` - recompute `auto` from the transcript;
- `report` - text by class: steps, accepted minimum, tokens, thinking, errors, violations;
- `export --csv PATH` - flat table, one row per attempt, `auto` expanded into `auto_*` columns;
- `orch [--session ID|PATH]` - the orchestrator session (default: the newest `.jsonl` in the project's folder): the
  model's reply turns by task; a turn started by a `<task-notification>` belongs to that agent's task, the rest is
  "user/other". Writes `orch.jsonl` into the live data and prints a table (turns, tokens by kind, cost at API prices).
  It reads only usage, model and task id and never prints message text;
- `snapshot` - copies the live `attempts.jsonl` and `baseline.jsonl` into `docs/ladder/` (byte-for-byte, atomically)
  for a commit. Only at task merge, not every turn.

Transcript: `~/.claude/projects/<project>/<session>/subagents/agent-<id>.jsonl`, next to it `agent-<id>.meta.json`
(model, effort, finished). The collector searches all project folders for the file.

## Orchestrator workflow

1. Launch the executor (background, `general-purpose`): the first prompt line is
   `LADDER: task=<N> class=<id> step=<1-15>`, the parameters `model` and `effort` match the step. If the attempt
   continues after a raise, add `prev=<id of the previous attempt>` to the prompt. Without the line, or if the step
   does not match model/effort, the `PreToolUse[Agent]` hook refuses.
2. After launch, the `PostToolUse[Agent]` hook records the attempt as `running` (agentId from the tool response).
3. Acceptance: close the attempt with `close` (outcome, rounds, violations, findings, tests, `--economy`). If the step
   is raised, start a new attempt with `prev=`. The `Stop` hook reminds once about finished but unclosed attempts (by
   the board file: a line marked merged or dropped; without a line, by age of the finished work, 30 min).
4. Merging a task: before the commit the orchestrator runs `ladder.py snapshot` in the main copy and puts
   `docs/ladder/*.jsonl` into the same commit as the task. Without a snapshot the commit carries no data.
5. Summary: `ladder.py report` and `export --csv` for charts. To the owner, show one main table:
   `| Class | Tasks | Attempts | Model | Effort | Start -> accepted | Verdict |` ("Tasks" is how many tasks of the
   class were done and accepted), with the model and effort of the step on which the class was accepted or is running
   now; do not show outcome counters (accepted / raised / dropped / running); above the table state how many agents
   work now. Detailed tables (growth by task, violations) only on request.

## Task classes: the minimum step that coped

Taken from `ladder.py report` (the minimum accepted step per class). With no accepted attempt: "no data". The sample
is small (one or two attempts per class): it is evidence, not a conclusion about the class. Decide the starting step
of a class only after three identical outcomes (rule above).
