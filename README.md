# Install with an AI agent

Paste this into Claude Code (terminal, VS Code, Cursor or another editor with the Claude Code extension):

> Install the plugin from https://github.com/Reactobus/claude-orchestra for this project.

Steps for the agent:

1. Find the `claude` command. Try `claude --version` first. If it is not on `PATH` (usual inside an editor
   extension), use the copy bundled with the extension: the one with the highest version number (compare the
   numbers, not the text: 2.1.340 is newer than 2.1.99) of
   `anthropic.claude-code-*/resources/native-binary/claude` (`claude.exe` on Windows) under `~/.vscode/extensions`,
   `~/.vscode-insiders/extensions`, `~/.cursor/extensions` or `~/.windsurf/extensions`.
2. Run, with that command:

   ```
   claude plugin marketplace add Reactobus/claude-orchestra
   claude plugin install orchestra-kit@claude-orchestra --scope project
   ```

3. Turn on auto-update: `marketplace add` writes `extraKnownMarketplaces.claude-orchestra` into
   `~/.claude/settings.json`; add `"autoUpdate": true` next to its `source` (see "Turn on auto-update" below).
4. Add `output/orchestrator/` to the project's `.gitignore`.
5. Tell the user to run `/reload-plugins` (or open a new session) and then say "orchestrator, come". The hooks load
   only after that.

If no `claude` command can be found, ask the user to type these two lines in the chat instead of step 2. Install
them into the same scope as step 2 (`project`): in the `/plugin install` dialog choose the project scope, the one that
`--scope project` selects; a user-scope install would put the plugin in every project.

```
/plugin marketplace add Reactobus/claude-orchestra
/plugin install orchestra-kit@claude-orchestra
```

# Turn on auto-update

Auto-update of a third-party marketplace is off by default. Add this object to `.claude/settings.json` of the project or to
`~/.claude/settings.json`; if the file already has content, merge the `extraKnownMarketplaces` key into the existing
top-level object:

```json
{
  "extraKnownMarketplaces": {
    "claude-orchestra": {
      "source": {"source": "github", "repo": "Reactobus/claude-orchestra"},
      "autoUpdate": true
    }
  }
}
```

New hooks apply after `/reload-plugins` or in a new session. Docs: https://code.claude.com/docs/en/plugins/host-marketplace.md

# orchestra-kit

[![tests](https://github.com/Reactobus/claude-orchestra/actions/workflows/tests.yml/badge.svg)](https://github.com/Reactobus/claude-orchestra/actions/workflows/tests.yml)

A plugin for [Claude Code](https://claude.com/claude-code) that orchestrates several parallel sessions.
One session acts as the **orchestrator**: it does not do the work itself, it hands tasks to background **executor**
agents, keeps a task board, and accepts the results. Around that sit protective hooks, a model ladder, and a shared
queue for heavy runs.

What you get:

- **Roles.** Skills `orchestrator` and `executor` (plus an optional `humanizer` skill for prose).
- **Protective hooks.** Destructive git commands, recursive deletes, secret dumps, writes to tracked files from the
  shell, unbounded device streams (`tail -f /dev/zero`) and similar actions are blocked or turned into a question to
  the owner.
- **Model ladder.** Every executor attempt is recorded (model, effort, tokens, errors); tasks start on the cheapest
  step and are raised only when the work fails acceptance.
- **Heavy-run queue.** `scripts/lockq.sh` serializes expensive commands (builds, full test runs, benchmarks) across
  sessions and hands out slots by CPU and memory load; a watcher kills stuck holders.
- **Optional remote build machine** helper (`scripts/vm.sh`).

The plugin is named `orchestra-kit` (the `claude-` prefix is reserved for plugin names); the repository is
`claude-orchestra`.

## Where the scripts live

The commands below use `<plugin>` for the plugin folder. After an install from the marketplace it is
`~/.claude/plugins/cache/claude-orchestra/orchestra-kit/<version>/` (the value of `CLAUDE_PLUGIN_ROOT` in the hooks).
The scripts are not in your project, so run them with the full path, for example
`bash "<plugin>/scripts/lockq.sh" status`. Inside the skills, `${CLAUDE_PLUGIN_ROOT}` is filled in automatically.

## Quick start

1. Install, once per project clone (or use `--scope user` once for all your projects):

   ```
   claude plugin marketplace add Reactobus/claude-orchestra
   claude plugin install orchestra-kit@claude-orchestra --scope project
   ```

2. Optional: copy `templates/orchestra.json.example` to `<project>/.claude/orchestra.json`. Without it every setting
   has a default (`bash "<plugin>/scripts/config.sh" check` prints `config ok: defaults`), so the plugin works as is.
3. Open a session in the project and say **"orchestrator, come"**. That session now plans, keeps the board and
   launches executors; it does not edit code itself.
4. The orchestrator starts each executor as a background agent. The first line of the agent prompt is
   `LADDER: task=<id> class=docs step=3`, and the agent's `model` and `effort` must match step 3 (Haiku, high). A launch
   without the line is refused by a hook. The check is on by default (`ladder.enforce`, since 0.10.62); to turn it off,
   set `"ladder": {"enforce": false}` in `.claude/orchestra.json` (then the ladder only records the attempts).
   A class not listed in `ladder.class_start` starts at step 1; `doctor` and the session start warn about missing starts.
5. When an executor needs a build or a full test run, it goes through the queue:
   `bash "<plugin>/scripts/lockq.sh" run tests q 15 "full test run" -- make test`.

The queue and ladder state is written to `output/orchestrator/` in your project: add that folder to `.gitignore`.

To check the guards without starting a session, run `python scripts/smoke_hooks.py`: it replays the sample tool calls
through the hooks and prints how many decisions differ from the expected ones.

## Why these pieces

**Orchestrator and executors.** One long chat that plans, codes and tests runs out of context and loses track of
goals. Here the orchestrator session only assigns, tracks and accepts. Each executor works in its own git worktree
and branch, reports in a fixed format (up to 15 lines) and merges only after the orchestrator's "ok". After a context
compaction the `after_compact.py` hook prints the recovery steps, so the orchestrator picks its role up again.

**Guards.** Agents run shell commands on your behalf, and some mistakes are hard to undo. The guard hooks stop the
common ones before they run and show the reason to the agent, which then asks you. Real hook output:

```
git push --force origin main
  block: destructive git commands (reset --hard / rebase / force push) require explicit approval: show the command and ask first.
git -c core.hooksPath=/dev/null commit -m x
  block: overriding core.hooksPath bypasses the git hooks (same as --no-verify): ...
git commit --no-verify -m x
  block: skipping git hooks is forbidden: --no-verify (and --no-post-rewrite) on commit, merge, push, ...
rm -rf /home/me/project
  block: recursive deletion requires explicit user confirmation: name the exact paths and ask. Approved roots are in .claude/hooks/delete-allow.txt (absolute paths, no variables).
printenv
  ask: The command prints environment variables without an exact key list. Variable values are often secrets. ...
```

Recursive deletes pass only inside the roots listed in the allow-list file (`hooks.delete_allow_file`, default
`.claude/hooks/delete-allow.txt`, absolute paths). Files with the extensions in `hooks.model_extensions` cannot be
deleted, moved or overwritten from the shell outside `hooks.model_exempt_dirs`; `hooks.protected_dirs` marks whole
folders as read-only. The default extension list is empty (no file type is protected), so set your own, for example
`["psd", "sqlite"]`, to protect the files you care about. The same list decides which files the own-test registry
(`<paths.state_dir>/own-test-files.txt`) may delete. A second registry, `<paths.state_dir>/agent-created.jsonl`, is
written by the hook `agent_registry.py` only: it lists the model files the agent itself created (a Write that created
a new file created at most 10 minutes earlier, or the answer of one plain curl upload to a local `/api/` address with
`saved` / `path`; a chain, a pipe, echo or a GET records nothing). A plain `rm` of a listed file needs no question; a
file that is not listed stays read-only. Entries are dropped by the hook when the file is gone.
Zones (0.10.48): the project sets `hooks.own_test_zones` (folders) and `hooks.own_test_extensions` (for example `["stl", "blend",
"png", "jpg", "3mf", "json", "gz"]`) in its `orchestra.json`. A new file with one of these extensions created in a zone is
recorded the same way (Write, or a Blender MCP call: `blender_registry.py` compares the paths named in the code before and
after the call; a file that existed before is never recorded). A folder the agent created inside a zone is recorded too;
a recursive delete of it by its exact path needs no yes only while every file in it is a recorded file of the agent. Masks,
files outside the zones and files the owner added later stay refused. A zone inside a `hooks.own_test_forbidden` root still
works: the agent's registry lines strictly inside a zone are not dropped by the ban (0.10.49); own-test-files.txt lines
under a forbidden root are always dropped. The model cannot add lines (shell
writes are denied, an added line by Edit or Write asks the owner; removing lines is allowed).

The agent's own test artifacts (copies, probe uploads, test folders) are recorded with `scripts/artifacts.sh add <path> --task N --agent NAME`
into `<paths.state_dir>/artifacts.jsonl`. Only paths inside `artifacts.roots` are accepted; a model file, a mask, a variable,
`..` or a forbidden root is refused. After the merge, `scripts/artifacts.sh clean --task N` removes the task's artifacts that
the project's `artifacts.reference_check` (an argv list; exit 0 - no reference; placeholders `{path}`, `{path_alt}` and
`{name}`, the last part of the path) finds unreferenced. Without that check nothing is removed. The guard lets a recursive `rm` pass only for registered and
unreferenced paths. The Stop hook `artifact_question.py` blocks a reply that asks the owner to delete such an artifact or a
folder in `artifacts.test_roots` (switch `hooks.artifact_question`).

Agent test folders (0.10.52): `hooks.agent_test_dirs` lists templates such as `<root>/<N>`, where `<N>` is exactly one
folder name. A recursive delete of exactly one such folder needs no yes; the root itself, a folder two levels down, a
mask or `..` stay blocked. The default is empty (nothing is allowed by this rule).

Names of a particular project are settings, not plugin code; all defaults are empty:

- `presence.mass_programs`, `presence.mass_commands`: programs and command patterns whose run without a narrowing
  flag (`--only`, `--dry-run`, `status`...) makes `presence.py` ask the owner first; `presence.small_plan_script` and
  `presence.small_plan_ops`: a run of that script on a plan file of at most that many operations does not ask.
- `hooks.migration_rule` (off by default) with the `migration_rule` group: the "migrate what you touch" reminder.
  `text` is the deny reason, `rule_names` are the names of your rule in chat (`["touched - migrated"]`), `from_lang` /
  `to_lang` the stacks (`"Python"` / `"Rust"`), `extra_patterns` more waiver phrases. The old key `hooks.port_waiver`
  still works as `hooks.migration_rule`.

**Model ladder.** Always picking the strongest model wastes money; always picking the cheapest wastes time. The ladder
starts every task class on step 1 and raises the step only after a recorded failure, so after a few tasks you can see
which class of task needs which model. Tokens, errors and context size are read from the agent transcripts, not from
the agent's own words. A real `ladder.py report` (token columns say "no data" because no transcript was attached to
these test records):

```
== docs (2 att.), minimum accepted step: 8
  step  3 Haiku high | task A | escalated | red rounds ? | violations 0 | ... | agent a1
      economy: nothing extra: small task
      escalation: criterion 2: red tests after done
  step  8 Sonnet high | task A | accepted | red rounds ? | violations 0 | ... | agent a2
      economy: nothing extra: accepted at once

== refactor (1 att.), minimum accepted step: 2
  step  2 Haiku medium | task B | accepted | red rounds ? | violations 0 | ... | agent a3
```

**Heavy-run queue.** Three agents each starting a full test run or a build on one workstation freeze it, and timings
measured next to someone else's run are wrong. `lockq.sh run` puts every heavy command in line. `q` runs next to
other `q` jobs while CPU is below 80% and memory below 70%; `take` waits for an idle machine (use it for benchmarks).
If a command hangs, the watcher kills its process tree after the time ceiling you gave it, so one stuck job does not
block everyone else.

```
bash "<plugin>/scripts/lockq.sh" run build q 20 "release build" -- make release
bash "<plugin>/scripts/lockq.sh" status      # who holds a slot, who waits, last load, watcher heartbeat
```

**Evidence and writing hooks.** `diagnostic-evidence` expects every cause-and-effect claim to carry a label
(`CONFIRMED`, `INFERENCE`, `ASSUMPTION`) and blocks a final answer that states a cause with no evidence;
`code_claim_evidence` rejects a `CONFIRMED` that rests on reading code alone. `cold_reader` and `humanizer_guard`
check text meant for other people (a page, a document, a message to a colleague): no traces of the chat, no
AI-sounding prose. `self_learning` asks the agent to write an entry in the error journal when it admits a mistake.

**Presence mode and housekeeping.** Say "going to sleep" or "I'm away" and `presence.py` forbids `AskUserQuestion`, so
the agents decide on their own and leave a list of deferred items; "mode: I'm here" turns it off. `orphans.py` reports
queue holders killed by the watcher, worktrees with unmerged work, old unmerged branches and duplicate task numbers.
`doctor.py` warns at session start if a hook is registered both in the project and in the plugin.
`scripts/limitwake.py` (run by the watcher) notices sessions stopped by an account usage limit and wakes them after
the reset. Off by default: set `"limitwake": {"enabled": true}` in `.claude/orchestra.json`. It reads and wakes only
the sessions of the current project.
`scripts/stallwake.py` (run by the watcher, 0.10.40) warns the orchestrator about agents that are silent for 40 minutes
or that finished without a SendMessage or a closed ladder attempt; since 0.10.41 also jobs on the build machine that
hang (`vm.sh jobs`), and agents that wait on their own background work get no alarm until 120 minutes.
Off by default: `"stallwake": {"enabled": true}`.
See `docs/run-queue.md`, "Stall wake-up".

## Requirements

- Claude Code with plugin support, `git`, `bash` (Git Bash on Windows).
- Python 3.12 or newer (CI runs 3.12 and 3.13). The hooks use only the standard library.
- The hooks and their tests run on Windows, Linux and macOS (CI covers `windows-latest`, `ubuntu-latest` and
  `macos-latest`).
- The heavy-run queue (`scripts/lockq.sh`) runs on Windows (Git Bash and PowerShell 7 `pwsh`), Linux and macOS. On
  Linux it needs only bash, coreutils, awk and sed (it reads `/proc`); on macOS only the stock tools (bash 3.2, `ps`,
  `top`, `vm_stat`, `sysctl`). Windows and Linux were run live; macOS is covered by the CI job `queue self-test`
  and was not run on a real Mac. Two parts stay Windows-only: the per-command memory cap (`scripts/memcap.py`, a
  Windows Job Object) and the memory guard (`scripts/memguard.ps1`).

## Install

```
claude plugin marketplace add Reactobus/claude-orchestra
claude plugin install orchestra-kit@claude-orchestra --scope project
```

or, inside a session: `/plugin marketplace add Reactobus/claude-orchestra`, then
`/plugin install orchestra-kit@claude-orchestra`.

`--scope user` enables the plugin for every project on the machine; `--scope project` records it in the project's
`.claude/settings.json`. An `enabledPlugins` entry in a committed settings file does not install the plugin on a
new machine: run the install command once per machine.

Updating: to turn auto-update on, see the top of this page. Other ways: `/plugin` -> Marketplaces ->
claude-orchestra (the Cursor and VS Code extension has no auto-update switch there, only update and remove). To update
by hand, run `claude plugin update orchestra-kit@claude-orchestra`.

## Configure a project

Copy `templates/orchestra.json.example` to `<project>/.claude/orchestra.json` and edit it. Every project-specific
value lives there; environment variables `ORCHESTRA_<KEY>` override a value (for example
`ORCHESTRA_QUEUE_SLOTS_CPU_MAX_PCT=75`). Invalid configuration never breaks the hooks: unknown keys are ignored, a
wrong type falls back to the default, broken JSON falls back to all defaults. Check it with
`bash "<plugin>/scripts/config.sh" check`; list every key with `python "<plugin>/hooks/impl/config.py" keys`.

Key groups:

- `project.*`: name, main working copy, parent folder of worktrees, health command, changelog file, check command.
- `paths.*`: state dir (default `output/orchestrator`), board file, tasks dir and registry, errors dir, ladder dir,
  guidance file for the evidence protocol.
- `ladder.*`: task classes file, minimum step per class (`ladder.min_level`), starting step per class
  (`ladder.class_start`), extra transcript folders for the collector (`ladder.transcript_dirs`, since 0.10.58: a second
  account's `projects` folder, empty by default), agent types the ladder hook skips (`ladder.exempt_agent_types`), the task-number pattern that
  makes an exempt type checked again (`ladder.task_ref_regex`, since 0.10.47), the `LADDER:` line format,
  context warning threshold, `ladder.ask_on_user_order` (default `true`, since 0.10.46 it no longer decides a launch:
  an explicit order of the owner - a message that names the model and the task number, or the last message that names
  the model - lets the launch through without a question; the attempt records the quote as `override`).
- `ladder.accept_checks` (default `true`) and `ladder.check_empty_words`: the acceptance check of `ladder.py close`
  (see above) and the words refused as evidence.
- `ledger.*`: request ledger (0.10.7): `ledger.enabled` (default `true`), the file of requests
  (`ledger.file`, default `output/orchestrator/requests.jsonl`), and `ledger.grace_min` (default 10): an open request
  older than that blocks the end of the turn once. Close a request with `bash <plugin>/scripts/ledger.sh close <id>
  --task <N> [--agent NAME] | --answered | --declined "why"`; `ledger.sh list` shows the open ones.
  A message with several things is split first (since 0.10.71): `ledger.sh split <id> "<thing 1>" "<thing 2>" ...`
  (each thing a verbatim piece of the message; what the things leave out must have no work verb, else the split is
  refused and prints the rest), then `ledger.sh close <id> --part "<words>" <resolution>` per thing;
  the request is closed when every part is. `close <id> --task N` on a text with two or more different work verbs,
  or longer than 200 characters, is refused with the whole text: split it, or state `--one-thing` (the row is then
  marked `one_thing`). `--answered` is refused while the text has a work verb (`ledger.work_verbs`,
  Russian and English roots by default); `--task N` is refused when `paths.open_items` is set and N is not a row of
  that registry. The full text of a request is shown (up to 1500 characters).
- `paths.open_items` (default empty, since 0.10.71): the open registry of the project (a table, task number in the
  first column); empty - `--task` is not checked against it.
- `hooks.*`: one boolean switch per optional hook (see below), protected dirs, model file extensions, delete
  allow-list file.
- `guard.*`: `owner_approved_bypass`, `allow_remote_branch_delete`, `shell_repo_writes` (+ `shell_repo_writes_exempt`),
  `interpreter_writes` (default `true`: an interpreter writing a tracked file asks the owner; `false` - the ask rule is silent).
- `hands_off.*` (0.10.60): `allow` (regular expressions of the command, file path or tool name the orchestrator may
  do by hand), `exempt_paths` (extra editable paths), `tracker_tools` (regular expressions of MCP tool names that are
  tracker changes); switch `hooks.hands_off` (default `false`). `in_use.exempt` (regular expressions of command text
  that need no IN-USE line); switch `hooks.in_use_guard` (default `false`).
- `queue.*`: slot thresholds (CPU 80%, memory 70%), slot check period, name of the scheduled watcher task.
- `machines.*`: remote build machine (`machines.remote.enabled`, host, work dir, `machines.remote.commands`: which
  commands `lockq.sh run` sends there) and the night window.
- `api_secret_echo_guard.extra_hosts`: extra host regexes treated as sensitive.
- `public_push.repos`: list of `owner/name` public repositories (default `reactobus/claude-orchestra`, so a project
  without the key is checked too; empty - the guard is silent). A `git push` to one of
  them is denied until the main session has read the full patch of the range (`scripts/public_review.sh show <dir> <a>..<b>`)
  and approved it with the printed hash (`approve <dir> <a>..<b> <hash>`); a subagent cannot approve. A new HEAD needs a new approval.
  `public_push.private_words_file` (default `~/.claude/orchestra-private-words.txt`, outside the repository): one word per
  line; a match in the added lines, commit messages or authors of the commits the push adds denies the push (the word is
  not printed). A new branch is scanned only for commits not yet on the remote.
  Without Python the push is denied (fail-closed).
- `evidence.labels`, `cold_reader.extra_terms`, `command_evidence.*`, `self_learning.watch_paths`,
  `hook_placement.*`, `clock.*`, `page.port`, `orphans.*`, `doctor.autoupdate_hint`.

## Start working

In a session of the project, say one of the trigger phrases:

- **"orchestrator, come"** / "you are the orchestrator" - loads `skills/orchestrator`: the session keeps the board
  (`paths.board`), launches executors as background agents, relays reports, and restores its role after a context
  compaction.
- **"you are the executor"** - loads `skills/executor`: work in your own git worktree and branch, report in a fixed
  format, merge only after the orchestrator's go-ahead.

Project rules (what may be touched, what must not be committed, what counts as done) stay in the project's
`CLAUDE.md` and `docs/`; the skills point to them instead of duplicating them. The executor report looks like this:

```
<name> | task N | <working | done, waiting for ok | merged | waiting for answer>
Done: 1-3 lines.
Numbers: tests, hashes, time before/after - with labels (CONFIRMED)/(INFERENCE)/(ASSUMPTION).
To commit: branch and commit message.
Questions: up to 3 lines per question, or "none".
Next: 1 line.
```

## Model ladder

Executors are launched with a first prompt line `LADDER: task=<N> class=<id> step=<1-15>` and the matching
`model` and `effort`. The `PreToolUse[Agent]` hook refuses a launch without the line, with a mismatched step, or below
the minimum step configured for the class (`ladder.min_level`). Steps 1-15 are every model (Haiku, Sonnet, Opus)
times every effort (low, medium, high, xhigh, max). Task classes are lines of the form ``- `<id>` - <definition>``
in the file named by `ladder.classes_file` (default `docs/ladder/classes.md`); `ladder.py start` refuses an unknown
class. An explicit order of the owner (see `ladder.ask_on_user_order`) lifts the model, effort, step and class-start
refusals with no question; the class list and `ladder.min_level` still apply. Full description: `docs/model-ladder.md`.

```
python "<plugin>/hooks/impl/ladder.py" report          # per-class text summary (example above)
python "<plugin>/hooks/impl/ladder.py" export --csv F  # flat table, one row per attempt
```

`report` prints one block per class. The orchestrator turns it into a short table for the owner:

| Column | Meaning |
|---|---|
| Class | task class id (defined in `ladder.classes_file`) |
| Tasks | tasks of the class done and accepted |
| Attempts | executor launches, including failed ones |
| Model, Effort | the step on which the class was accepted (or is running now) |
| Start -> accepted | step the class started on and the step that was accepted |
| Verdict | one-line conclusion for the class |

Other commands: `start`, `close ID --outcome accepted|escalated|abandoned --economy TEXT` (an `accepted` close needs one
`--check "<requirement> => <evidence>"` per owner request of the task; the evidence is what the orchestrator saw itself,
not the agent's report; switch `ladder.accept_checks`), `collect`, `orch`,
`snapshot`. Token and error numbers are collected from agent transcripts, never typed by hand.

## Heavy-run queue

```
bash "<plugin>/scripts/lockq.sh" run <name> take|q <minutes> "<what>" -- <command...>
bash "<plugin>/scripts/lockq.sh" status
```

`q` takes a slot (several run at once while CPU < 80% and memory < 70%); `take` is exclusive (benchmarks and
profiles). The watcher (`lockq.sh watchd`) removes holders that exceed their time ceiling, whose process tree died,
or that burn no CPU for 10 minutes. Waiting is done inside the command: the agent's turn stays open until the slot is
granted and the command finishes. See `docs/run-queue.md`, including the section "Typical failures".

On Windows `hooks/impl/watchd_install.py` (SessionStart, only when `queue.watchdog_task` is set) registers a
Scheduled Task through a small shim stored in the plugin data directory, so plugin updates do not break the task path.
On Linux and macOS start the watcher yourself (`bash "${CLAUDE_PLUGIN_ROOT}/scripts/lockq.sh" watchd`, from cron, systemd or launchd);
`docs/run-queue.md` has the details.

## Remote build machine (optional)

`scripts/vm.sh` runs build and test commands on a remote machine over SSH. It is off by default
(`machines.remote.enabled`). The host comes from `machines.build_host` or `VM_HOST`, the Windows work directory from
`machines.build_user_dir` or `VM_WORK_WIN`. When it is on, `lockq.sh run` refuses local `pytest` and build commands and
points to `vm.sh`; start the task description with `home:` to run locally anyway.

The script runs only when you set `ORCHESTRA_VM_SCRIPT` to the plugin's `scripts/vm.sh` path in the `env` of
`~/.claude/settings.json`. A copy inside a project is never run. The Windows work folder is `VM_WORK_WIN` (or
`machines.build_user_dir`), and the Rust crate built for a workspace is `VM_RUST_CRATE` (default `rust/supporter_rs`).

## Hooks

Switch a hook off with `"hooks": {"<switch>": false}` in `.claude/orchestra.json`, or
`ORCHESTRA_HOOKS_<SWITCH>=false`. Hook state lives in `CLAUDE_PLUGIN_DATA/state`, outside the project. Decisions can be
checked on sample JSON with `python scripts/smoke_hooks.py`.

Not every hook has a `hooks.<name>` switch. The switch names are the keys printed by
`python "<plugin>/hooks/impl/config.py" keys | grep ^hooks`; they are not always the file name (`self_learning.py` is switched by
`hooks.self_learning` and `hooks.error_logger`; `clickup.py` by `hooks.clickup_offer` and `hooks.clickup_milestone`).
The following have no hook switch: `doctor.py`, `watchd_install.py` (inactive without `queue.watchdog_task`),
`after_compact.py`, `compact_skill_gate.py`, `class_start_guard.py`, `plugin_stale.py`, `presence.py`, `ladder.py`,
`orphans.py`, `tts_cleanup.py` and the command guard `validate-bash.sh` / `guard.py`
(its optional parts are set with `guard.*`, `hooks.protected_dirs`, `hooks.model_extensions`); `hook_placement.py` is
switched by `hook_placement.enabled`. To turn off the whole plugin, disable it with `/plugin`.

On by default:

| Hook | Event | What it does |
|---|---|---|
| doctor.py | SessionStart | reports hooks duplicated between the project and the plugin; one line when auto-update of the plugin's marketplace is off (`doctor.autoupdate_hint: false` silences it) |
| watchd_install.py | SessionStart | registers the queue watcher task (Windows, only with `queue.watchdog_task`) |
| agent_watch.py | UserPromptSubmit, SessionStart | `AGENT CHECK` line for each running agent that is silent for 60 min, running for 3 h, or over 85% of `ladder.context_warn_tokens`; one line per agent per 15 min; a silent agent also goes to `alerts.log`; switch `hooks.agent_watch` |
| after_compact.py | SessionStart (compact) | restores the role after context compaction; sets the compact mark only in an orchestrator session (a Skill `orchestrator` call or an agent launch with a `LADDER:` line in the transcript) and puts the model ladder table into the text |
| request_ledger.py | UserPromptSubmit, Stop, SessionStart (startup, compact) | orchestrator sessions only: records the owner's requests as open rows in `output/orchestrator/requests.jsonl`; blocks the end of the turn once when a row is older than `ledger.grace_min`; lists the open rows at session start. Close with `scripts/ledger.sh` |
| compact_skill_gate.py | PreToolUse (Agent, SendMessage), PostToolUse (Skill, Read) | after compaction, denies agent launches and messages until the orchestrator skill is re-read (Skill or Read of SKILL.md) |
| clock.py | UserPromptSubmit, PostToolUse | injects the current time line |
| diagnostic-evidence.py | UserPromptSubmit, Stop, SubagentStop | evidence protocol: blocks unsupported causal claims |
| presence.py | UserPromptSubmit, PreToolUse, Stop | owner-presence mode: "going to sleep" forbids questions to the owner |
| start_work_scope.py | UserPromptSubmit | "let's start" does not authorize edits without a plan |
| humanizer_guard.py | UserPromptSubmit, PreToolUse, Stop | prose for people goes through the humanizer skill |
| cold_reader.py | UserPromptSubmit, PreToolUse, Stop | text for others must not carry traces of the chat |
| validate-bash.sh / guard.py | PreToolUse Bash, PowerShell | destructive git (incl. `git clean` without `-f` when `clean.requireForce` is switched off by `-c`, `--config-env`, `GIT_CONFIG_*` or `git config clean.requireForce false`; the dry run `-n` passes), recursive deletes, protected model files (`hooks.model_extensions`) |
| env_dump_guard.py | PreToolUse Bash, PowerShell | dumping the whole environment: ask (deny in bypass mode) |
| allow_guard.py | PreToolUse Bash, PowerShell | subagent runs `lockq.sh allow` (one-time heavy-run permission): deny; the main session passes |
| api_secret_echo_guard.py | PreToolUse Bash, PowerShell | `curl` with a secret that prints the response: ask |
| ladder.py | PreToolUse/PostToolUse Agent, Stop | ladder line check, attempt record, reminder to close attempts |
| deferral_guard.py | Stop | orchestrator sessions: a task deferred to "later" without a named reason (shared file, dependency) while fewer than `guard.parallel_min` agents run: block once |
| orphans.py | UserPromptSubmit | reports orphaned processes and worktrees |
| orphan_stop.py | Stop | orchestrator sessions: a working copy with work that has not moved for `orphans.stop_idle_min` minutes (360), with no live agent or "waits for owner: <what>" line on the board for its task: block once |
| stale_stop.py | Stop | orchestrator sessions: a running ladder attempt whose agent has finished, or that is older than `stale_stop.ladder_hours` (6) hours with no live agent; an origin branch not merged into origin/main that no live board line and no `orphans-ignore.txt` line covers: block once |
| post_edit_check.py | PostToolUse Edit, Write | syntax check of the edited file and `project.check_command` |
| code_claim_evidence.py | Stop, SubagentStop | a "CONFIRMED" label from a single code read: block |
| secret_in_temp.py | Stop, SubagentStop | advice to put a secret into a temp folder: block |
| self_learning.py | Stop | error-log checklist and block for an admitted mistake with no log entry |
| hook_placement.py | PreToolUse Write, Edit | keeps shared hooks in the plugin and project-specific ones in the project |
| class_start_guard.py | PreToolUse Write, Edit, MultiEdit (matcher in `hooks.json` includes MultiEdit since 0.10.19) | denies a raised `ladder.class_start` in `.claude/orchestra.json` without 3 escalated attempts; a new class above step 1 is denied |
| plugin_stale.py | PreToolUse Agent | once per session: a warning when the window runs an older orchestra-kit than the one installed |
| tts_cleanup.py | SessionStart | Windows only: removes the Scheduled Task and the firewall rule named `orchestra-kit TTS speaker` left by versions 0.4.x; does nothing else and has no switch |

Off by default (enable with `"hooks": {"<switch>": true}`):

| Hook | Event | What it does |
|---|---|---|
| secret_file_dump_guard.py | PreToolUse Bash, PowerShell | printing a whole secrets file: ask |
| copyable_block.py | UserPromptSubmit, Stop | text meant for copying goes in a code block |
| disk_space_evidence.py | Stop, SubagentStop | disk space is stated only from a measurement of this turn |
| in_use_guard.py | PreToolUse Bash, PowerShell | a stop or restart of a service or database, a shutdown, reboot or suspend of a VM or host, the removal of access: deny until an `IN-USE:` line names who uses the object (see below); switch `hooks.in_use_guard` |
| clickup.py | UserPromptSubmit, Stop | offers to record finished tasks in a tracker |
| skill_advisor.py | UserPromptSubmit, PostToolUse | suggests a skill by configurable rules |
| publish_docs_guard.py | PreToolUse Bash, PowerShell | documents committed to shared repos must be humanized and chat-free |
| public_push.py | PreToolUse Bash, PowerShell | a push to a `public_push.repos` repository: private words and the main session's approval of the range |
| command_evidence.py | UserPromptSubmit, Stop | commands are given only after checking two sources |
| infra_question_docs_first.py | Stop | no question about an environment fact before searching the docs |
| commit_checklist.py | PreToolUse Bash, PowerShell | checklist before `git commit` |
| staged_json_guard.py | PreToolUse Bash, PowerShell | commit with invalid JSON in the index: deny |
| fix_revert_check.py | UserPromptSubmit | "it did not help": first account for and revert failed edits |
| migration_rule.py | PreToolUse Agent, SendMessage | denies waiving a "migrate what you touch" project rule (text and names from `migration_rule.*`) |
| context_guard.py | PreToolUse SendMessage; UserPromptSubmit (`prompt`, arms the owner's `same agent:` waiver) | denies messages to an agent whose context grew past the limit; the waiver must come from the owner's prompt |
| part_done_nudge.py | PostToolUse Bash | after a push by a large-context subagent: write the resume note and finish |
| hands_off.py | PreToolUse Bash, PowerShell, Edit, Write, MultiEdit, NotebookEdit, mcp__* | orchestrator session only: no commit, push, merge, tag, VM or service control, tracker change, or edit of a repository file by hand; hand it to an executor (see below) |
| agent_registry.py | PostToolUse Write, Bash, PowerShell | records the model files and zone files (`hooks.own_test_zones`) and folders the agent created (`agent-created.jsonl`) and drops the entries of deleted files |
| blender_registry.py | PreToolUse and PostToolUse mcp__blender__execute_blender_code | notes the zone paths named in the Blender code that do not exist yet, records those that exist after the call (same registry) |
| artifact_question.py | Stop | blocks a reply that asks to delete the agent's own recorded test artifacts or a test root (`artifacts.test_roots`) |

**Orchestrator keeps its hands off (`hands_off.py`, 0.10.60, off by default: `"hooks": {"hands_off": true}`).** In a
session where the orchestrator role is active (the `orchestrator` skill was called, or an agent was launched with a
`LADDER:` line) and only in the main session (a subagent call carries `agent_id` and passes), the hook denies the
changing actions: `git commit`, `push`, `merge`, `tag`, `cherry-pick`, `rebase`, `revert`, `am`; switching a VM or a
host on or off (`Start-VM`, `Stop-VM`, `Restart-VM`, `govc vm.power`, `virsh`, `VBoxManage`, `qm`, `ssh <host>
shutdown`/`reboot`); starting, stopping or restarting a service, container or database (`systemctl`, `service`,
`Start-Service`/`Stop-Service`/`Restart-Service`, `sc`, `net`, `docker`, `kubectl`, `pg_ctl`); taking access away
(`userdel`, `Remove-LocalUser`, firewall blocks, `gh ssh-key delete`); a change in an issue tracker or a code host (an
MCP tool of a tracker server that creates, updates or deletes; `curl`/`gh`/`tea`/`glab` POST, PUT, PATCH or DELETE to a
tracker API; `gh issue|pr create|edit|close|merge|comment`); an Edit, Write, MultiEdit or NotebookEdit of a file inside
any git repository, and a shell write into a tracked file. It passes the board and the task registry (`paths.board`,
`paths.task_registry`), the task folders (`paths.tasks_dir`), the state folder (`paths.state_dir`), `output/`, the error
log (`paths.errors_dir`), the extra paths of `hands_off.exempt_paths`, every read, and anything matching a regular
expression of `hands_off.allow` (standing exceptions of the project, for example `"^git merge --squash"`; default
empty). The refusal says to hand the work to an executor. `hands_off.tracker_tools` adds regular expressions of MCP
tool names that count as a tracker change. Reading commands (`git status`, `git log`, `systemctl status`, `Get-VM`,
`gh pr list`, `curl -X GET`) pass; so do `-WhatIf` and `--dry-run` forms and text inside quotes or heredocs that only
store data.

**Who uses the object now (`in_use_guard.py`, 0.10.60, off by default: `"hooks": {"in_use_guard": true}`; when on, every session and every agent).** Before a stop or
restart of a service or database, a shutdown, reboot or suspend of a VM or host, or the removal of access (a user, a
key, a group member, a token, a firewall block), the session must say who is using that object at this moment, in one
line in the `description` of the command, in a comment of the command, or in the assistant text of the same turn:

```
IN-USE: <object>: enabled by <who, when>; sessions <who is logged in or none>; connections <clients connected now or none>; chat <what the work chat says about it or none>
```

All four fields are filled; "none" is an answer, `?`, `unknown`, `TBD` or an empty field is not. A line in the text must
name an object that appears in the command. Russian field names (`включил`, `сессии`, `подключения`, `чат`) are
accepted. Without a valid line the command is denied, and the refusal names the commands that answer the four
questions (who switched it on, `who`/`quser`, `ss -tnp`/`pg_stat_activity`, the work chat). Not covered: a script file
run by name (its text is not in the command), a stop by process id. `in_use.exempt` (regular expressions of the command
text, default empty) lets own throwaway objects pass; a command that itself creates the object with `systemd-run
--unit` or `docker run --name` and has no `ssh` passes. `scripts/replay_hands_off.py` replays both mechanisms over
past session journals (every hit is one line of JSON), the way a new heuristic is checked before it is switched on.

Writes to tracked files from the shell (`>`, `tee`, `sed -i`, `python -c "open(..., 'w')"`, `Set-Content`) are denied
when `guard.shell_repo_writes` is true (it is off by default); use Edit/Write instead. An interpreter (python, node,
pwsh) that writes a tracked file (`open(..., 'w')`, `writeFileSync`, `Set-Content`) asks the owner, whatever the key
is; writes to `output/`, the temp folder and untracked files pass. A write whose path is a variable or an argument in
code run from the shell (`open(p, "w")`, `Path(arg).write_text(...)`) is judged by the file names in the same code: a
tracked file with such a name asks the owner, and is denied when `guard.shell_repo_writes` is true (0.10.68). Remote branch deletion is denied
unless `guard.allow_remote_branch_delete` is true. The `# owner-approved` marker lifts "ask the owner" decisions, model
file and recursive-delete bans, and an own-test registry write, but only with the owner's evidence in the session:
his last real prompt (origin `human`, not a summary or a notification) is at most `guard.owner_approval_minutes` old
(30), and has a line that starts with an approval word from `guard.owner_approval_words` (in its first 60 characters)
with no negation on that line (no, not, don't). Quoted parts (`> ` lines, «...», "...", `...`) are left out of that
check, so a quoted «file was not deleted» is not a no. Every path of the action must be the same path (exact after
normalization) as a token of that approval line or of the up to 3 non-empty lines directly above it (a pasted block
can sit there), or of the assistant message just before the prompt when that message asks about deleting or overwriting
the path. Quotes count as text for the path. The path matches with either slash and with any case of the drive letter. A prompt longer than 200 characters approves
only the paths it names itself. A command without paths needs its own text in the
prompt or in that question. One yes lifts one command: the reply is then spent (state file
`owner-approval-used.json`). Outside bypassPermissions a lifted command is an ask in the confirmation window. The
questions file is no evidence. Parent folders, `.`, `..`, `~`, masks, variables and roots are never approved. Without
the evidence the marker does nothing (`guard.owner_approved_bypass` is the switch, false by default). Hard denials
(git rewrite, prod, secret folders) are never lifted. `owner_approval.py` holds the check.

A reboot or shutdown of a host over ssh is refused like the other disk and reboot commands, except for a host listed in
`guard.reboot_hosts` (0.10.57; address or `user@address`, default empty): one command `ssh <host> "shutdown /r ..."` (or
`Restart-Computer`, `Stop-Computer`) to that listed host is lifted by the owner's yes in chat that names the address.
A local shutdown, a host outside the list, a second command in the same line and disk operations stay refused.

A branch merged into `origin/main` or into the project's work branch counts as merged: its clean-up needs no yes.
The work branch is `git.work_branch` (a name), else the first line of `git.work_branch_file`, else `branch.txt` next to
`paths.board` when that file exists; a missing, empty or malformed name means `main` (0.10.66).

Work saved in the project archive needs no yes (`archive_evidence.py`, folder `guard.archive_dir`, default
`output/archive`, relative to the project; untracked files of a copy above `guard.archive_max_mb`, default 200 MB, are not
archived). `git stash drop stash@{N}` is allowed when an archive file holds the same
bytes as `git stash show -p --include-untracked stash@{N}`; `git worktree remove --force <folder>` is allowed when an
archive file holds the same bytes as `git diff HEAD --binary` of that folder (a clean folder needs no archive; a folder
with untracked files is never saved by this rule). `git worktree remove` of a copy is refused with or without
`--force` when the copy is live (0.10.53): a tracked or untracked (not ignored) file changed within
`guard.live_copy_minutes` (default 30). A copy with nothing to lose needs no yes: no change against HEAD, no untracked
file, and HEAD an ancestor of `origin/main`. Ignored folders are not read. The archive does not lift a live copy; the
owner's yes naming the folder does. `git branch -D <branch>` of a branch not merged into origin/main is
allowed when an archive file holds the same bytes as `git diff origin/main...<branch> --binary`, or when the archive holds
`<branch with / as __>.bundle` (make it with `bash scripts/branch_archive.sh <branch>`, which also verifies it; or by hand with `git bundle create <archive>/<name>.bundle <branch>`) that `git bundle verify`
accepts and whose tip is the branch's current tip (a branch that moved on after the bundle needs the yes again). Without a matching
archive file the owner's yes naming the object is still needed. `worktree remove --force` also deletes ignored files
(output/, .venv), which the patch does not cover; a plain `git worktree remove` already deleted them. The archive is compared by sha256 of the whole file: one changed byte is a different patch.
Three git operations are lifted by a yes that names the exact object, no marker needed: `git branch -D <branch>`,
`git stash drop stash@{N}` (an exact ref; a bare `stash drop` is refused), and `git checkout .` / `git restore .`.
Each git stage runs in its own folder: the session folder, moved by `cd`, `pushd`, `Set-Location` before it in the same
command and by `git -C <dir>`. The yes must name the object and that folder (full path, any spelling). A folder that
cannot be told (a variable, a substitution, a subshell) is refused. The yes is the owner's prompt or the newest answer
of an AskUserQuestion dialog after it; the answer must start with an approval word and carry no negation, and the dialog
text must name the object. A branch already merged into `origin/main` is deleted without a yes, checked in the folder the command runs in:
it is an ancestor of `origin/main`; or every commit of it is in `origin/main` as the same patch (`git cherry` marks all of
them `-`); or its changes are in `origin/main` as content (a squash merge): for every file the branch changed against the
merge-base, the file in `origin/main` equals the file at the branch's end, and a file the branch deleted is absent there
too; or one commit of `origin/main` has the same patch-id as the branch's whole diff against the merge-base (a squash
commit still counts after later commits on `origin/main` changed the same files); or (0.10.52) the branch's task number
(the first run of 2-4 digits in its name, `perf/706-ch3a` -> 706) is a whole number in a commit message of `origin/main`
after the merge-base AND every change of the branch is in `origin/main` as content: each added line occurs there at least
as often as the branch adds it, each removed line no more often than the base keeps it after the removals, and a file
only the branch has is not there. This covers a squash commit that also carries other work (a version bump, CHANGELOG,
a changed line of the same file). A branch without a number in its name never takes this way. A
branch with a commit that is not in `origin/main` keeps the yes needed; the check uses the local `origin/main`, so run
`git fetch` first. `reset --hard`, rebase, force push, `clean -f`, a `git clean` without `-f` that runs with
`clean.requireForce` switched off in the same command or by `git config clean.requireForce false` (git's own guard
against `clean` without `-f`), `checkout --force`, `stash clear` and history rewrites are never lifted, whatever the yes says. Each yes lifts one
command, compound commands included.

## Troubleshooting

- **A hook blocked a command that is fine.** The block message names the rule. Switch the hook off (see above), add
  the folder to `hooks.delete_allow_file` for deletes, or ask the owner to name the exact paths in chat, then add
  `# owner-approved` to the command (see the evidence rule above).
- **Settings seem ignored.** Run `bash "<plugin>/scripts/config.sh" check`: it lists unknown keys and wrong types, which the
  hooks themselves skip silently. `doctor.py` prints the same at session start.
- **A hook runs twice.** The project has its own copy of a plugin hook. `python hooks/impl/doctor.py` lists the
  duplicates; delete the project copy.
- **No hook output at all.** `hooks/run.sh` looks for a working Python in this order: `ORCHESTRA_PYTHON` (set it in
  your user settings `env` if you want a specific interpreter), `py`, `python3`, `python`; the project's `.venv` is
  not used. A Microsoft Store stub named `python3` does not count. Without a working Python the guard hooks refuse
  the command with a reason; the other hooks stay silent. Check `py -c "import sys"` in Git Bash.
- **The queue stands still.** `bash "<plugin>/scripts/lockq.sh" status` and `output/orchestrator/run.log`; start the watcher
  (`lockq.sh watchd`) if its heartbeat is stale. More cases: `docs/run-queue.md`.

## Tests

```
python -m pytest -q tests
python scripts/smoke_hooks.py
```

See `CONTRIBUTING.md` for how to contribute and `SECURITY.md` for reporting vulnerabilities. Changes by version are
in `CHANGELOG.md`.

## Confidence labels

The diagnostic-evidence hooks accept the canon labels `CONFIRMED`, `INFERENCE`, `ASSUMPTION` (synonyms `INFERRED` and
`ASSUMED` also pass). The Russian `ПОДТВЕРЖДЕНО`, `ВЫВОД`, `ПРЕДПОЛОЖЕНИЕ` are always accepted too. Extra labels go in
`evidence.labels`.

## License

MIT, see `LICENSE`.
