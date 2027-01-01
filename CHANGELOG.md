# Changelog

## 0.10.74

- Task 1023: a refused recursive deletion (or a refused `variable as a command with a destructive flag`) whose paths
  are all inside the approved roots now names the ready command, one per path (`ssh <user@host> 'rmdir /s /q <path>'`,
  `rm -rf` for Linux, a local form otherwise). ssh options `-i <key>` and `-p <port>`, a trailing comment, `&` and a
  variable do not hide the path. The suggestion is shown only when it passes `recursive_allowed` and the full check;
  otherwise the old refusal text stays. The permissions themselves are not changed. Only the arguments of the deletion
  commands are suggested: a path of another command in the same text (dir, if exist, type, copy) or of an unused variable
  blocks the suggestion.
- Task 1027: a recursive deletion after `if exist`, `for ... do` or inside an ssh quote (`if exist X rmdir /s /q Y`) is
  refused when its path is outside the approved roots. Write the deletion as its own command.

## 0.10.73

- Request ledger: a message of our own background agent (`<agent-message ...>`, with or without the line "Another
  Claude session sent a message:" before it) is no longer recorded as the owner's request and does not block the end
  of the turn. A message that only contains these words in the middle stays a request. The message of another session
  (`<cross-session-message>`) is handled as before.

## 0.10.72

- Ladder: an attempt whose agent was resumed (a message from the orchestrator or a background notice) and works again
  is no longer reported as "agent finished, not processed" and no longer blocks the end of the turn. The agent's
  journal decides: after its last end_turn line, a new line means it is working. A finished agent that is resumed and
  finishes again is still reported. The field `ended` is cleared while the agent works and set again on the second
  finish. A resumed agent that goes silent is named by `stale_stop.ladder_hours` (6 h) again: an agent counts as live
  only while the last line of its journal is younger than that limit; without a journal it counts as live, as before.

## 0.10.71

- Request ledger: a message with several things is split and closed per thing. `ledger.sh split <id> "<thing 1>"
  "<thing 2>" ...` declares the parts (each a verbatim piece of the message; a part that is not in the message is
  refused); `ledger.sh close <id> --part "<words>" --task N | --answered | --declined "why"` closes them, one or several
  per command. The request is closed when every part is closed; `ledger.sh list` shows the parts one by one with what
  closed each. A one-thing request closes as before.
- `split` checks what the named things leave out: a rest of the message with a work verb refuses the split and prints
  the rest to add as a thing; a rest without a work verb but with a question mark or more than 20 letters splits and
  prints `not covered: ...`; a rest of punctuation only splits silently.
- `--answered` is refused while the text has a work verb (`ledger.work_verbs`: Russian roots, matched inside a word,
  and English roots, matched at a word start). The refusal lists the verbs found.
- `close <id> --task N` without `split` is refused when the text has two or more different work verbs or is longer than
  200 characters: the refusal prints the whole text and both forms (split, or `--task N --one-thing`, a statement that
  it is one thing, kept in the row as `one_thing`). Before, a compound message closed as one task and its other things
  were lost. A short request with one verb closes as before.
- `--task N` is refused when `paths.open_items` is set and N is not a row of that registry (empty by default: not checked).
- `list`, the Stop reason and the session-start context show the whole text of a request (up to 1500 characters, before
  200). Old rows are read as before.
- Covered by `tests/test_request_ledger.py`: the compound message refused on `--answered`, split into three parts and
  closed one by one, verbatim refusal, a part with a work verb, the registry check, a one-thing request.

## 0.10.70

- The queue watcher moves its hang point on any CPU change of 3 s or more (up or down) from the remembered point, at
  every check. Before, a point taken during a pause between runs (CPU 0.0) could make a live series look hung and get
  killed. Only a holder with no such change for `LQ_HANG_S` seconds in a row is now killed. Covered by
  `tests/test_lockq_hang935.py` (four cases on the real `watch()` function, fake clock; the pause case fails on 0.10.69).

## 0.10.69

- Task 934: `bash <script>.sh "text"` is not a shell wrapper for the deletion-by-selection rule. A search or message
  argument with `| rm` or `| del` (`bash open.sh add 934 x "text | rm text"`, `bash vm.sh read out > o; grep -E "a|rm b" o`)
  was refused. Now bash or sh that runs a script is not a wrapper when: only options -n -x -e -u come before the script,
  the script name ends with `.sh`, there is no `--` among its arguments, and it is not lockq.sh nor vm.sh / tjs.sh
  with `run`. Every other shell in a line still wraps the whole line, as before. Nothing else changed: old-versus-new
  on 78 commands, 7 changed, all `bash <script>.sh` allowed (`tests/test_guard_quotes934.py`). Escaped quotes and
  line breaks inside quotes stay refused, as before.

## 0.10.68

- Writes into tracked git files from code run by the shell are checked when the path is a variable or an argument, not
  a literal. Two forms got past `guard.shell_repo_writes`: an interpreter held in a variable (`"$python_bin" - <<'EOF'`,
  which was not recognised as an interpreter) with `open(p, "w")`, and a script written by a heredoc and run in the same
  command with `Path(arg).write_bytes(...)`. A code write with a non-literal path is denied when a string literal of the
  code names a tracked file (for example `pyproject.toml`, or a file name matched by the end of a tracked path); reads
  of such a literal (`Path("x").read_text()`) do not count. The interpreter detection also accepts a `"` or `'` after
  the name (`python.exe"`). Over-approximation by design: a script with a non-literal write that also names a tracked
  file is denied. Bash commands of one day of journals: 4 newly denied, none allowed again; one of them is a false
  denial (a script that writes its own scratch repository and names a tracked file). Scripts written by the Write tool
  and run later are not inspected (known gap).

## 0.10.67


- A subagent's context compaction no longer marks the main session. `after_compact.py` (SessionStart, source compact)
  treats a compaction as a subagent's only on a positive sign: an explicit `agent_id` in the input, or a subagent
  journal of the session (`<journal folder>/<session_id>/subagents/*.jsonl`) changed in the last 2 minutes whose last
  `compact_boundary` is not older than 30 seconds and is newer than the main journal's last boundary. The newest 20
  journals by mtime are read, and only their tails. A subagent gets only the executor recovery line: no compact-gate
  mark, no orchestrator steps, no model ladder, no agents block. Every other case - no main boundary, an old main
  boundary without a fresh subagent boundary, no subagent folder, an unreadable journal - keeps the previous behaviour
  (the mark follows the session's orchestrator state), so a boundary that is not written yet never weakens the gate.

## 0.10.66

- A project's work branch is a second merged-into ref next to `origin/main`. Settings: `git.work_branch` (a name) and
  `git.work_branch_file` (a file whose first line is the name); without them, `branch.txt` next to `paths.board` is
  read when it exists. A missing, empty or malformed name (not `[A-Za-z0-9._/-]`, a leading dash, `..`) means `main`.
  A branch merged into either ref counts as merged: its clean-up needs no yes (`guard.git_lift`, `worktree_live`,
  `_nothing_to_lose`, `archive_evidence.branch_archived`). The other checks are unchanged: force push, `reset --hard`
  and the other refused operations are refused as before. `orphans.py` and `stale_stop` list an origin branch only when
  it is merged into neither ref; `part_done_nudge` also recognises a push to the work branch; the compaction text names
  both refs.

## 0.10.65

- Task 676 (review): `scripts/worktree_remove.sh` refuses (exit 5, before any step) a folder that is the main copy
  itself (real path, case and slashes ignored), a folder nested in the main copy or the other way round, and a folder
  that is not a worktree of the main copy (`git worktree list`; the main copy is its first entry). `save_tools` makes the
  same check and refuses a real `.tools` of the copy that is the same folder as the main copy's `.tools` (a link either
  way). A file of the copy that is a hard link of the main copy's file is not a match: it is archived as missing. The
  copy's `.tools` that is a link is removed as a link, as before.
- Task 676: `scripts/worktree_remove.sh` removes a real `.tools` folder of a working copy (it refused with exit 3 before).
  Every file of the folder is matched by sha256 against the main copy's `.tools` (any path); a file that the main copy
  does not have is copied to `<archive>/<stamp>-<copy>.tools/` with `<stamp>-<copy>.tools.manifest.json` (path, size,
  sha256), each copy is checked by sha256, and only then the folder is removed. The script prints what matched, what
  was archived and where. Refused (exit 3, nothing removed): a link or junction inside `.tools`, a total of missing
  files above `ARCHIVE_TOOLS_MAX_MB` (default 500, environment variable), a secret-like name, any copy error. The main
  copy's files are only read. A link `.tools` is removed as before.

## 0.10.64

- Task 676: the agent clears its own linked working copies without a yes. A recursive delete (`rm -rf`,
  `Remove-Item -Recurse`) of a folder strictly inside a copy listed by `git worktree list` is allowed when no file with
  a model extension is at or under it and the copy is not live (guard.worktree_live, guard.live_copy_minutes). The main
  copy, the copy folder itself, a path outside every copy and a copy holding a model file are still refused
  (guard.worktree_inner_allowed).
- Task 676: a browser profile of the page check (`page-check-<id>/Default/...` inside the copy's `output/` or in a
  folder named by a flag such as `--port`) is not a secret. `archive_evidence` does not archive it; it goes with the copy
  on `git worktree remove --force`, and the script's journal line says how many files went that way.
- Task 676: `tar`, `robocopy` and `xcopy` with a model file are refused (checked, no change needed). A `cp` or
  `Copy-Item` of a model file as a source stays allowed: it reads the file (test_guard_entry).

## 0.10.63

- Task 676: a compound command whose extra parts are harmless (`cd` into the repository, `date`, `echo`, `| tail`,
  `2>&1`, `;`, `&&`) gets the decision of its single git command. The redirection `2>&1` was read as branch names
  (`2`, `1`), so `git branch -D <merged> 2>&1 | tail -1` was refused. Now the file descriptor digit is not a word
  (cmdparse) and redirection targets are not git arguments (guard.git_lift). A dangerous part still gets the block.
- Task 676: a working copy with untracked files is archived before its removal. `scripts/worktree_remove.sh` first
  writes `<name>-<stamp>.patch` (tracked changes), `<name>-<stamp>.tar` (untracked files) and
  `<name>-<stamp>.manifest.json` (sha256 of each file) into `guard.archive_dir`, then runs `git worktree remove --force`.
  `worktree_archived` accepts such a copy only when the patch and every untracked file match the manifest byte for
  byte; a file not in the manifest or a different hash is not saved (the owner's yes is needed). Secret-like and
  browser-profile names are never archived. New setting `guard.archive_max_mb` (default 200): above it, no archive.
- `scripts/worktree_remove.sh` removes `.tools` only when it is a link (junction or symlink). A real folder with files
  made Directory.Delete fail (IOException); now the script exits 3 and leaves the copy alone.
- `scripts/worktree_remove.sh` refuses a live copy first (a file changed within `guard.live_copy_minutes`, the same rule
  as the hook): exit 4, nothing touched. The hook sees only the script command, not the `--force` inside it.

## 0.10.62

- Model ladder (task 893): `ladder.enforce` is on by default. A project that never set the key was not checked at all; now an unset key means the check is on, and only an explicit `"ladder": {"enforce": false}` turns it off.
- A class missing from `ladder.class_start` starts at step 1 (it was unlimited before).
- Refusal texts say what to do: the `LADDER:` line to add and where the step table is; the `LADDER-OVERRIDE` line
  is written by the owner in their own chat message (a line in the agent's prompt does not count); the switch-off JSON.
- `doctor` (also at session start, once per session, not after a compaction) warns when `ladder.enforce` is false,
  when `ladder.class_start` is empty, or when classes from `ladder.classes_file` are missing from it; each warning
  carries a ready JSON fragment for `.claude/orchestra.json`.

## 0.10.61

- In use (task 864): `in_use_guard.py` is off by default (`hooks.in_use_guard` = true switches it on); 0.10.60 shipped it on.

## 0.10.60

- Hands off (task 864): new hook `hands_off.py` (PreToolUse Bash, PowerShell, Edit, Write, MultiEdit, NotebookEdit,
  `mcp__*`). In the orchestrator session (the `orchestrator` skill was called or an agent was launched with a `LADDER:`
  line; a subagent call with `agent_id` passes) it denies the changing actions: git commit, push, merge, tag,
  cherry-pick, rebase, revert, am; switching a VM or a host on or off; starting, stopping or restarting a service,
  container or database; taking access away; a tracker or code-host change (a tracker MCP tool that creates, updates or
  deletes; curl, gh, tea, glab POST, PUT, PATCH, DELETE to a tracker API; `gh issue|pr create|edit|close|merge|comment`);
  an Edit, Write, MultiEdit or NotebookEdit of a file inside a git repository, and a shell write into a tracked file.
  Passes: the board and the task registry, the task folders, the state folder, `output/`, the error log, any read. The
  refusal says to hand the work to an executor. Off by default: `hooks.hands_off` = true switches it on. Standing
  exceptions: `hands_off.allow` (regular expressions of command, path or tool name), `hands_off.exempt_paths`,
  `hands_off.tracker_tools`.
- In use (task 864): new hook `in_use_guard.py` (PreToolUse Bash, PowerShell; every session and every agent; on by
  default, switch `hooks.in_use_guard`). A stop or restart of a service or database, a shutdown, reboot or suspend of a
  VM or host, and the removal of access need a line `IN-USE: <object>: enabled by <who, when>; sessions <...>;
  connections <...>; chat <...>` in the command `description`, in a comment of the command, or in the assistant text of
  the turn (naming an object of the command), with all four fields filled ("none" is an answer, "?" is not). Without it
  the command is denied with the sample and the commands that answer the questions. `in_use.exempt` passes own
  throwaway objects; a command that itself creates the object (`systemd-run --unit`, `docker run --name`) passes.
- New `action_classes.py`: which side effect a shell command has, from the parsed words (wrappers, ssh, PowerShell
  script blocks and cmdlets; heredoc bodies fed to `cat`, `python`, `git` and PowerShell here-strings are data;
  backticks in single quotes are text; ssh options in a variable and `$VAR 'remote command'` are looked into).
- `cmdparse.py`: `sudo -n` and `doas -n` take no value (`-n` was read as `nice -n 5`, so `sudo -n systemctl stop x` lost
  its command). This also makes the guard see such commands.
- New `scripts/replay_hands_off.py`: runs both mechanisms over past session journals, one JSON line per hit.
- Tests: `tests/test_hands_off_864.py` (classification hits and passes, bash and PowerShell forms, the orchestrator,
  agent and ordinary session, board, output, error log and read passes, the allow list, tracker tools, IN-USE lines).

## 0.10.59

- Guard (task 676): a branch squash-merged into origin/main is deleted with `git branch -D` without a yes also when
  the branch holds the agent's journal (`Tasks/`, `output/`, e.g. a CHECKLIST) or a conflict was resolved in the squash
  commit. The squash checks (`_squash_merged`, `_squash_patch_merged`, `_content_in_main`) read only the code paths:
  `Tasks/` and `output/` are excluded (`CODE_PATHS` in `guard.py`). Code that origin/main does not have still blocks.
- Guard (task 676): `git worktree remove` of a copy whose branch is squash-merged into origin/main is not refused as
  "live" because of a fresh journal file: the copy counts as nothing to lose when it has no uncommitted or untracked
  code (`Tasks/`, `output/` do not count) and its branch is merged by the same rules. A copy with fresh uncommitted
  code is still refused.

## 0.10.58

- Ladder and stallwake: a foreground command that outlived its timeout and was moved to the background ("Command did
  not complete within its 120s timeout and was moved to the background (ID: <id>)") counts as a live background command,
  as a launch with "Command running in background with ID" does (`ladder.py` `BG_LAUNCH_RE`, `stallwake.py`
  `BG_START_RE`). Before, such an agent that ended its turn while the command ran was taken as finished, and
  `stale_stop.py` asked to close its attempt. The sign still needs the completion notice with the same `<task-id>`.
- Ladder: `ladder.transcript_dirs` (list, default empty) gives extra projects folders whose agent transcripts the
  collector searches after `~/.claude/projects`, e.g. the projects folder of a second account. The folder names are not
  in the code; the key lives in `.claude/orchestra.json`.
- Tests: `tests/test_waiting_agent_807.py` (both launch texts with and without the completion notice, the stallwake
  count, the extra root after and before the default one, a missing extra root, the default value of the key).

## 0.10.57

- Guard: a reboot or shutdown of a listed host over ssh can be lifted by the owner. A host in the new key
  `guard.reboot_hosts` (address or `user@address`, default empty) gets `ssh <host> "shutdown /r ..."`, `Restart-Computer`
  or `Stop-Computer` when the owner's yes in chat names that host; one yes lifts one command (`guard.py`,
  `remote_reboot_host`). The refusal for a listed host without such a yes names the address it needs. Local shutdowns,
  hosts outside the list, a second command in the same line and disk operations keep the hard refusal.
- Tests: `tests/test_reboot_hosts_841.py` (listed host with and without a yes, a yes naming another host, a yes without
  the host in the list, local shutdown, a second command, a remote disk operation, one yes spent by one command).

## 0.10.56

- Ladder: an agent that ended its turn while one of its own background commands is still running is not finished. The
  sign comes from the agent transcript: a tool_result "Command running in background with ID: <id>" with no later
  task-notification carrying the same `<task-id>`. While such a command is live, `collect_one` leaves `ended` empty, the
  ladder Stop check skips the attempt, and `deferral_guard.py` and `orphan_stop.py` count the agent as working. Before,
  `stale_stop.py` asked to close the attempt of an agent that was only waiting for its own run.
- Tests: `tests/test_ladder_hook.py`, `tests/test_orphan_stop.py`, `tests/test_deferral_guard.py` (waiting on background
  work - not finished; background notified - finished; no background - as before).

## 0.10.55

- Tooling: `scripts/branch_archive.sh <branch>` saves a local branch as `<guard.archive_dir>/<branch with / as __>.bundle`
  (default `output/archive`), checks it with `git bundle verify` and that its tip is the branch's tip, and keeps an older
  bundle of the same branch under a new `.bundle.old` name. After it, `git branch -D <branch>` needs no yes while the
  branch stays at that tip (the 0.10.48 rule, unchanged). The block message for a branch not merged into origin/main now
  names this script. Tests: `tests/test_branch_archive_script.py`.

## 0.10.54

- Stop guard (`stale_stop.py`, new hook after `orphan_stop.py`): the orchestrator's turn cannot end over stale work that
  nothing reports. Two blocks, once per turn: a ladder attempt with outcome running whose agent has finished (the same
  test as after_compact.py: `ended` is set), or that started more than `stale_stop.ladder_hours` hours ago (new key,
  default 6) with no live agent; and a branch of origin not merged into origin/main that no board line with a live agent
  names and no `orphans-ignore.txt` line matches. The block lists the items and the three ways out (close the attempt,
  merge or archive and delete the branch, a reason line in `orphans-ignore.txt`). Switch: `stale_stop.check` (new, true).
  Any error - silence (fail-open).
- Tests: `tests/test_stale_stop_762.py` (finished agent blocks, old attempt with and without a live agent, young and closed
  attempts pass, unmerged origin branch blocks, ignore line passes, board line with a live agent passes, board line
  without one blocks, merged branch passes). `scripts/smoke_hooks.py` has a silent case for the new hook.

## 0.10.53

- Worktree remove (`guard.py`, task 676): `git worktree remove` of a live copy is refused, with or without `--force`. A
  copy with nothing to lose needs no yes: no change against HEAD, no untracked (not ignored) file, and HEAD is an
  ancestor of `origin/main` (the main working copy's HEAD when there is no `origin/main`). Otherwise the copy is live
  when a tracked or untracked (not ignored) file, as `git ls-files -c -o --exclude-standard` lists them, changed no
  earlier than `guard.live_copy_minutes` ago (new key, default 30, `config.py`). Ignored folders (`.venv`, build caches,
  `output/`) are not read. The refusal names the file and its age. The archive patch does not lift a live copy; the
  owner's yes naming the folder does. More than 20000 listed files, a git error, or an unreadable file - refused (fail
  closed).
- Tests: `tests/test_live_copy_676.py` (fresh file refused, all files old allowed, `--force` with an archived patch and a
  fresh file refused, the owner's yes lifts it, file cap, missing folder, threshold, 25000 old ignored files plus one
  fresh ignored file pass, clean copy on a main commit with fresh files passes, commit outside main refused, git error
  refused). `tests/test_self_cleanup.py`: a plain `git worktree remove` is now a finding; its test copies are aged.

## 0.10.52

- Branch clean-up (`guard.py`): a branch squash-merged into `origin/main` counts as merged when its squash commit carries
  other work too (a version bump, CHANGELOG, a changed line of the same file). Such a branch is deleted without a yes when
  its task number (from the branch name) is a whole number in a commit message of `origin/main` after the merge-base AND
  every change of the branch is in `origin/main` as content (added lines present, removed lines gone, no file only the
  branch has). A branch without a number in its name, or with a change missing from main, still needs the yes.
- Agent test folders (`hooks.agent_test_dirs`, new, empty by default): a recursive delete of exactly one folder matching
  a template with `<N>` (one folder name) needs no yes. The root, a folder two levels down, masks and `..` stay blocked.
- Tests: `tests/test_own_cleanup_676.py` (squash with other work, unmerged edits, no task number, removed line kept,
  file only in the branch, folder template allowed and refused).

## 0.10.51

- Command guard (`guard.py`): closes the gap where `git clean` deleted without `-f`. A `git clean` without `-f` (and
  without a dry run `-n`) is now refused when `clean.requireForce` is switched off in the same command: `git -c
  clean.requireForce=false clean -dx`, `--config-env`, or `GIT_CONFIG_KEY_n` / `GIT_CONFIG_VALUE_n` /
  `GIT_CONFIG_PARAMETERS` in the environment.
- `git config clean.requireForce <false>` (any scope: `--global`, `--local`, `--worktree`, `--file`) is refused with
  a reason: it switches off git's own guard for every later `git clean`. Reading it, `true` and `--unset` pass.
- Tests: `tests/test_clean_guard.py` (blocked, allowed, and the `clean -f` cases that stay blocked).

## 0.10.50

- Stop guard (`orphan_stop.py`, new hook after `deferral_guard.py`): the orchestrator's turn cannot end over an abandoned
  working copy. A copy with uncommitted edits or commits outside the base branch, idle for `orphans.stop_idle_min`
  minutes (default 360), blocks the Stop once, unless the board has a line about its task that names a live agent
  (an id of a running ladder attempt; the board may write its first 8 characters) or says "waits for owner: <what>". `orphans-ignore.txt` still exempts a copy.
  Silent on any error. Switch: `orphans.stop_check`.
- Tests: `tests/test_orphan_stop.py` on synthetic git copies (block, live agent, owner wait, young copy, ignored, commits, clean).

## 0.10.49

- Fix: a zone inside a `hooks.own_test_forbidden` root works. The agent's registry lines (agent-created.jsonl) that lie
  strictly inside one of `hooks.own_test_zones` are no longer dropped by the forbidden roots; before, the agent's own files
  in such a zone were never deletable. Lines of own-test-files.txt under a forbidden root are still dropped, and an agent
  line outside the zones under a forbidden root is still dropped. `deletion.registry_paths` (new keywords `agent_lines`,
  `zones`); tests `tests/test_forbidden_zone_registry.py`.

## 0.10.48

- Feature: `git branch -D` of a branch already in `origin/main` needs no yes also when one commit of `origin/main` has the
  branch's whole diff as the same patch (patch-id), or when `git cherry` marks every commit of the branch as present.
  The check holds after later commits on `origin/main` changed the same files (a squash commit keeps its patch; a later
  revert does not remove the branch from the merged set). The commit message is never read.
- Feature: `git branch -D` of an unmerged branch needs no yes when the archive (`guard.archive_dir`) holds
  `<branch with / as __>.bundle` that `git bundle verify` accepts and whose tip is the branch's current tip. A branch that
  moved on after the bundle keeps the yes. Module `hooks/impl/archive_evidence.py` (`branch_bundled`).
- Feature: the agent's own files in project zones. New settings `hooks.own_test_zones` (folders) and
  `hooks.own_test_extensions` (extensions), empty by default. A new file with such an extension created in a zone is
  recorded in `agent-created.jsonl`, and a plain rm of it needs no yes; a folder the agent created is recorded too, and
  a recursive delete of it by its exact path needs no yes while every file in it is recorded. Masks, files outside the
  zones and files the agent did not create stay refused.
- Feature: Blender MCP calls (`mcp__blender__execute_blender_code`) are recorded by the new hook `blender_registry.py`
  (PreToolUse and PostToolUse): zone paths named in the code that did not exist before the call and exist after it are
  recorded as the agent's. Tests: `tests/test_agent_zone_registry.py`, `tests/test_branch_bundle_archive.py`,
  `tests/test_squash_merged_branch.py`.

## 0.10.47

- Fix: the exemption of a type in `ladder.exempt_agent_types` no longer skips a launch whose prompt names a task. A
  prompt that matches the new setting `ladder.task_ref_regex` (default: `task`, `задача` or `задачи`, optional `:` or
  `#`, then a number of 2+ digits) or that has a `LADDER:` line is checked like any other background agent: it needs
  the `LADDER: task=<N> class=<id> step=<N>` line and the step the ladder allows. The refusal says so. A helper with no
  task number in its prompt stays exempt, `fork` stays always exempt, foreground launches are not checked.
  Module `hooks/impl/ladder.py` (`names_task`, `_is_checked`); tests `tests/test_ladder_hook.py`.

## 0.10.46

- Ladder: an explicit order of the owner lifts the refusal of the model, effort, step and class-start checks, with no
  AskUserQuestion. The order is an owner message that names the launch model and the task number of the `LADDER:`
  line, in any message of the transcript tail, or the owner's last message that names the model (as before). A
  message the owner sent in the middle of a turn (a queued command, or the user line "The user sent a new message while
  you were working") counts as the owner's. Quotes, pasted content and system reminders do not count. The class list
  and `ladder.min_level` still apply. The attempt records `override: owner order: <quote, 120 characters>`.
  Module `hooks/impl/ladder.py`; tests `tests/test_owner_order.py`.
- Deletion on Windows VMs: a `remote: <user>@<host> C:/work/` line now also allows `ssh <user>@<host> 'rmdir /s /q "<path>"'`
  (the path may be quoted, the closing quote must match) and `ssh ... 'powershell -NoProfile -Command Remove-Item
  -LiteralPath "<path>" -Recurse -Force'`. The path must stay inside the prefix; `&`, `;`, `..` and chains are refused.
  Module `hooks/impl/deletion.py`; tests `tests/test_deletion_remote.py`.

## 0.10.45

- Fix: the pytest run on GitHub Actions was red since 0.10.44. The plugin metadata test pinned a hand-written version
  (`0.10.43`); it now compares plugin.json with the newest CHANGELOG heading, so a release no longer turns it red.
  No hook behaviour changed.

## 0.10.44

- Clean-up without a new yes when the work is saved: `git stash drop stash@{N}` needs no owner's yes when an archive
  file holds the same bytes as `git stash show -p --include-untracked stash@{N}`; `git worktree remove --force <folder>`
  needs none when an archive file holds the same bytes as `git diff HEAD --binary` of that folder (a clean folder needs
  no archive; a folder with untracked files is never saved by this rule). Module `hooks/impl/archive_evidence.py`,
  key `guard.archive_dir` (default `output/archive`, relative to the project). The sha256 of the whole file must match.
- Guard: `git worktree remove --force` is a destructive finding now. Without a matching archive file the owner's yes
  naming the folder is still needed. A branch fully merged into origin/main is still deleted without a yes; a branch
  that differs in any file of its change is not merged.
- `git branch -D <branch>` of a branch that is not merged needs no yes when the archive holds the same bytes as
  `git diff origin/main...<branch> --binary`; without that file the yes naming the branch is needed.
- `worktree remove --force` deletes ignored files too (output/, .venv): the archive patch does not cover them. A plain
  `git worktree remove` without the key already deleted them, so this rule does not weaken the protection.
- Tests: `tests/test_self_cleanup.py` (stash drop and worktree remove allowed with the same bytes, refused without
  the archive, on a hash mismatch and with untracked files; a plain `worktree remove` is not a finding).
- README: the fallback `/plugin install` in "Install with an AI agent" names the project scope, and the newest bundled
  Claude Code copy is chosen by version number, not by name.
## 0.10.43

- Public push guard: the default `public_push.repos` is the plugin's own public repository (`reactobus/claude-orchestra`).
  The default was empty, so a project without the key was not checked at all (the guard was silent, not failing).
  Now any project is checked.
- Public push guard: a new branch scans only the commits the push adds (not yet on any remote-tracking ref of the
  remote). Before, the whole history of a new branch was scanned, so a word in published main blocked every new branch.
  The approval range for a new branch is unchanged (the whole history).
- Tests: the default list checks a project without the key; a new branch with a word only in published history is not
  denied by the word check; a word in a new branch's own commit is still denied.

## 0.10.42

- Reference check placeholder `{name}` (the last part of the path, the job id): a scene names a job as
  `"job": "<id>"`, so the project's check greps for that as well. Job folders named by a scene are kept
  (tests `test_job_named_by_synthetic_scene_is_kept`, `test_job_with_compact_json_scene_reference_is_kept`).
- Test artifacts: `hooks/impl/artifacts.py` and `scripts/artifacts.sh` record what the agent created
  (`add <path> --task N --agent NAME`, `<paths.state_dir>/artifacts.jsonl`) and remove it after the merge
  (`clean --task N`, `--dry-run`, `list`). Accepted paths are inside `artifacts.roots`; a model file, a mask, a variable,
  `..` or a forbidden root is refused. `clean` removes a path only when the project's `artifacts.reference_check` argv
  finds no reference (exit 0); without that check nothing is removed. The record is written by this module only.
- Guard: a recursive `rm` of a registered, unreferenced artifact (every path of the command) needs no question; the
  deletion syntax rules of `deletion.recursive_allowed` still apply. The record file is protected from shell writes.
- Stop hook `hooks/impl/artifact_question.py`: a reply that asks to delete a recorded artifact or a folder in
  `artifacts.test_roots` is blocked once per turn. Switch: `hooks.artifact_question` (default `true`).
- Keys: `artifacts.roots`, `artifacts.reference_check`, `artifacts.test_roots`, `hooks.artifact_question`.
- Tests: `tests/test_artifacts.py` (add accepts and refuses, clean removes unreferenced only, dry run, no check -
  nothing removed, guard allow and refusals, shell write to the record refused, Stop block and silence).
  A file that a project job's `source.json` (field `path`) names is kept: the reference check must look at the jobs.

## 0.10.41

- Stall watch, build machine: `vm.sh jobs` (new subcommand, one SSH call; the same JOB lines are in `vm.sh status`)
  prints each job of the machine with its age and the idle time of its log under `<work>\ws\<name>\output`.
  `scripts/stallwake.py` polls it at most every `stallwake.vm_poll_minutes` (10) and alarms on a job older than
  `stallwake.vm_job_minutes` (60) with a log idle for `stallwake.vm_log_minutes` (30), as "hung on VM". Off unless
  `stallwake.vm_script` is set; no answer from the machine means no alarm.
- Stall watch, background work: an agent with a background Bash (`run_in_background`) or a Monitor still open in its
  journal (no completion notice, no TaskStop) is "waiting background": no alarm, listed in `stallwake.json`, until
  `stallwake.background_minutes` (120). Before 0.10.41 such an agent was reported as not processed or silent.
- New config keys: `stallwake.background_minutes`, `stallwake.vm_script`, `stallwake.vm_repo` and `stallwake.vm_machines`,
  `stallwake.vm_poll_minutes`, `stallwake.vm_job_minutes`, `stallwake.vm_log_minutes`.

## 0.10.40

- Stall watch: `scripts/stallwake.py`, run by the queue watcher once a minute after `limitwake.py`. Off by default
  (`stallwake.enabled`). It lists orchestrator agents that are silent (ladder attempt running, agent not ended, its
  journal unchanged for `stallwake.silent_minutes`, default 40) and agents that ended without a SendMessage after their
  last write and with the ladder attempt still open. If a list is not empty and the last alarm is at least
  `stallwake.alarm_minutes` old (default 30), one `STALL` line goes to `alerts.log` and the orchestrator session gets
  one SendMessage through a short `claude -p` call. No call while the account is on a usage limit.
- Shared test: `after_compact.finished_unprocessed(row)` is the "agent finished, not processed" test of the
  after-compaction block and of the stall watch.
- Not included: a check of processes on a build VM (`vm.sh status` reports idle CPU, not log growth).
- Tests: `tests/test_stallwake.py` (silent and unprocessed agents, a SendMessage before and after the end, closed
  attempts, other projects' journals ignored, one alarm per window, names of the orchestrator session only, no call
  on a usage limit, switch off, sanitized alarm text).

## 0.10.39

- Allow guard: `hooks/impl/allow_guard.py` (PreToolUse Bash and PowerShell, subagent session only). A command that
  calls a `lockq` script with `allow` as its subcommand (`lockq.sh allow <name> "<reason>" [minutes]`) is denied in a
  subagent session: a one-time permission for a heavy run on the owner's machine is given by the orchestrator only.
  The main session is not affected. The check matches the literal words, so a subcommand held in a variable is not
  seen. Switch: `hooks.allow_guard` (default `true`).
- Tests: `tests/test_allow_guard.py` (subagent denied, main session silent, other queue subcommands and quoted text
  handled, the reason names the orchestrator).

## 0.10.38

- Acceptance check: `ladder.py close ID --outcome accepted` needs `--check "<requirement> => <evidence>"` (repeatable).
  The requirement is the owner's words; the evidence is what the orchestrator saw itself (command output, a number
  from a file, a preview, a hash), at least 15 characters and not an empty word (`ladder.check_empty_words`: done, ok,
  the Russian words for "done" and "verified", agent report, and its Russian form; compared without case). With a request ledger, the number of checks
  is at least the number of owner requests that carry the task (a request's `task` field or a closed row with
  resolution `task N`) and were opened after the end of the task's last accepted attempt (all of them if none was
  accepted yet). The refusal prints their texts (200 characters) and a line on how to close a request that is not
  about the attempt. Without requests, one check is enough.
  Pairs are stored in the attempt record (`checks`) and shown by `report` in one line per attempt. Escalated and
  abandoned attempts need no check. Switch: `ladder.accept_checks` (default `true`).
- Tests: `tests/test_ladder_hook.py` (accepted needs a check, empty and malformed evidence refused, count follows the
  task's requests, latest ledger state, other outcomes, switch off, report line).

## 0.10.37

- Agent watch: `hooks/impl/agent_watch.py` (UserPromptSubmit and SessionStart, main session only) adds an `AGENT CHECK`
  line to the context for each running agent with a problem, at most one line per agent per `agent_watch.repeat_minutes`
  (15). Three conditions: silent (the agent journal has not changed for `agent_watch.silent_minutes`, 60), running
  without an end for `agent_watch.running_hours` (3), context above 85% of `ladder.context_warn_tokens` (300000 x 85%).
  A silent agent also gets an `AGENT SILENT` line in `alerts.log` of the queue. Switch: `hooks.agent_watch`.
- The compaction "agents" block (`after_compact.py`) takes its rows and idle time from the same module; its threshold
  stays `after_compact.silent_minutes`.
- Tests: `tests/test_agent_watch.py` (silent, under-threshold, running, context at 85%, ended attempts, throttle,
  thresholds from settings, subagent session silent, hook output).

## 0.10.36

- A branch squash-merged into `origin/main` is deleted without a yes. The branch counts as merged when, for every file
  it changed against its merge-base with `origin/main`, the file in `origin/main` equals the file at the branch's end
  (a file the branch deleted must be absent there too). A differing file keeps the yes needed. The `git cherry` check
  is replaced by this content check, so a later change on `origin/main` to a file the branch changed now needs a yes.
  The refusal text suggests `git fetch` (the check uses the local `origin/main`).
- Tests: `tests/test_squash_merged_branch.py` (a squash-merged branch is deleted without a yes; a differing file or a
  deleted file present in `origin/main` needs the yes; an empty branch and a missing `origin/main` are handled).

## 0.10.35

- Queue: `lockq.sh run ... --progress <file or folder>`. When the output does not change (size or mtime) for
  `queue.stall_min` (default 20; env `LQ_STALL_S`), the watcher kills the tree as in a hang, releases the slot and
  writes `no output progress N min` to `run.log` and `alerts.log`. Without `--progress` the behaviour is unchanged.
- Queue stall alert: when entries wait and nobody got the lock or a slot for `LQ_QSTALL_S` (default 1800 s), a
  `QUEUE STALL` line goes to `alerts.log` at most every `LQ_QSTALL_EVERY_S` (default 1800 s): the number of waiters,
  the holder with its minutes and ceiling, and whether its `--progress` output grows. Nothing is killed.
- Tests: `scripts/lockq_test.sh` cases 8 (no-output kill, and a writing holder is kept) and 9 (queue stall alert).

## 0.10.34

- Owner's yes for three git operations: `git branch -D <branch>`, `git stash drop stash@{N}` and `git checkout .` /
  `git restore .` are lifted when the owner's yes names the exact object and its folder: the branch, the exact stash
  ref, or the working folder's full path. No marker is needed. The yes can be the owner's prompt or the newest answer of
  an AskUserQuestion dialog (the answer must start with an approval word and carry no negation; the dialog text must
  name the object). Before, a yes in a dialog never counted, so the owner's approval of a named deletion still stopped.
- Folder of each git stage: `git -C <dir>`, and `cd`, `pushd`, `Set-Location` before it in the same command, are
  followed; a folder that cannot be determined (variable, substitution, subshell) is refused.
- A branch fully merged into `origin/main` (ancestor, or the same patches by `git cherry`) is deleted without a yes.
- Not lifted, whatever the yes says: `reset --hard`, rebase, force push, `clean -f`, `checkout --force`, `stash clear`,
  history rewrites, aliases, and a pathspec other than `.`.
- Each yes lifts one command: the newest prompt and the newest dialog answer are both spent by the lifted command.
- Tests: `tests/test_git_owner_yes.py` covers the named and unnamed objects, negated answers, merged and unmerged
  branches, the never-lifted commands, and the spending of the yes.

## 0.10.33

- Public push guard: a push is a `git` word followed only by git's own options (such as `-C <dir>`, `-c key=value`)
  and then `push`, anywhere in the command, so `env`, `time`, `xargs`, `command` and `bash -c "..."` wrappers do not
  hide it. Text without `git` right before `push` (`echo '... push ...'`, `git diff a..fix/x-push-y`, `sed` scripts) is
  no longer denied with "No such remote". A doubt counts as a push: `echo 'git push'` is denied.
- Public push guard, approval state: `scripts/public_review.sh show` and `approve` need `CLAUDE_PLUGIN_DATA` and
  refuse without it. The push denial prints the `CLAUDE_PLUGIN_DATA="..."` prefix of the hook's state folder, so the
  approval is written where the hook reads it. Before, a shell without the variable wrote to another folder and the
  approval never took effect.
- Tests: `tests/test_public_push.py` covers text that mentions push, real pushes in command position, the CLI refusal
  without the variable, and a show and approve round trip through the hook's state folder.

## 0.10.32

- Public push guard: a Git Bash working folder (`/c/...`) is converted to the Windows form (`C:/...`) before the
  check runs. Before, the folder reached `git -C` as `c:/c/...`, the check failed and the push was refused.

## 0.10.31

- Agent-created model files: the new hook `agent_registry.py` records in `<paths.state_dir>/agent-created.jsonl` the
  model files the agent created - a Write that made a new file (`type: create`) created at most 10 minutes earlier, or
  the answer of one plain curl upload (-F, --form, -T, --upload-file, --data-binary @file) to 127.0.0.1, localhost or
  [::1] under `/api/`, with no chain, pipe, echo or substitution. A plain `rm` of a recorded file needs no question;
  unrecorded files stay read-only. The hook drops entries whose file is gone. The model cannot add lines: shell writes
  to the registry are denied, and an Edit or Write that adds a line asks the owner (removing lines is allowed).
- Owner's yes: the approval word must start a line, and that line must have no negation (quoted parts left out). The
  paths may stand in that line or in up to 3 non-empty lines above it, so a pasted block followed by "yes, delete" on
  its own line is recognized. Quotes do not hide a path, and both slashes and any drive-letter case match.
- Tests: `tests/test_agent_registry.py` (recorded and unrecorded files, server answers, registry protection, the
  owner's yes with quoted and differently slashed paths).

## 0.10.30

- Public push guard (`public_push.py`, key `public_push.repos`): a `git push` to a listed public repository is denied
  until the main session has read the full patch of the range (`scripts/public_review.sh show`) and approved the
  printed hash (`approve`). Subagents cannot approve. Fail-closed when the check fails or Python is missing.
- Private words: lines of `public_push.private_words_file` (outside the repository) in the pushed added lines,
  commit messages or authors deny the push; the word is not printed.
- CI: `scripts/public_tree_check.py` - forbidden strings (private project names, drive paths) in every tracked file,
  and Cyrillic only in the files listed in `scripts/public_cyrillic_allow.txt`.
- Tests: drive-letter paths in the placement and owner approval tests replaced by a neutral drive.

## 0.10.29

- Guard: ordinary commands no longer refused: `git commit -am "$(cat <<EOF ...)"`, `git push origin "$BRANCH"`,
  reading `orchestra.json` with a redirect, heredoc text that names a git command, `ssh host x; pkill y` (the verbs
  count only in the ssh part), `git restore --staged`, `grep "| rm" file.sh`, `curl -o` (only the output file is a
  target), and a mask or a variable path with a non-model extension (`rm build/*.o`, `"$TMP/out.txt"`).
- Guard: the protected settings (orchestra.json, delete-allow.txt, own-test-files.txt, presence.json) are refused by
  their write targets: interpreter code (`python -c`, a heredoc) and `git checkout|restore -- <file>` included.
- Owner approval: the approval word must start the reply (first 60 characters); a reply longer than 200 characters
  approves only the paths it names itself; a command without paths needs its own text in the owner's reply or in the
  assistant question; one yes lifts one command (state file `owner-approval-used.json`); outside bypassPermissions
  the lift is an ask in the confirmation window.
- Hooks: `ladder` and `infra_question_docs_first` use the shared `transcript.is_owner_prompt` (origin human).
- Scripts: `lockq.sh watchd` finds its interpreter like `config.sh` (a Store stub named python3 is skipped).

## 0.10.28

- Scripts: `vm.sh clean` passes the work folder to the remote Python (its filter had an empty path); a slot's run limit
  comes from the owner's record, not from the caller; a Git Bash run started from PowerShell or Python on Windows
  (parent pid 1) is no longer taken for an orphan.
- `lockq.sh watchd` replaces a watcher whose heartbeat is older than 120 s even if its pid is alive; `status` prints
  the thresholds in use and says what to set when `queue.watchdog_task` is empty.
- `config.sh` picks an interpreter only if it really runs (a Microsoft Store stub is skipped).
- `orphans.py` compares against the remote's default branch and reads non-ASCII file names (`-z` status).
- `memguard.ps1` recognises its project's processes with slashes normalised and case-insensitive; it restarts only the
  process that listens on the page port.
- `limitwake.py` starts a fresh state when the state file is damaged, skips records without a timestamp, and logs an
  unexpected error instead of losing it.
- `tts_cleanup.py` keeps its marker when a task or firewall rule could not be removed, so the next session tries again.
- Docs: README, CONTRIBUTING, SECURITY and the skills agree on hook switches, Python version, hook events and the
  report separator; commands for users use `"<plugin>/scripts/..."`; reporting a vulnerability uses the Security tab.
- Tests and comments no longer name a private project, its paths, file names or task numbers. CI pins pytest and does
  not keep checkout credentials.

## 0.10.27

- The `# owner-approved` marker counts only the owner's real prompt (origin `human`). Compact summaries, agent
  notifications, command output and messages of other sessions are not the owner's words.
- The questions file (`guard.owner_questions_file`) is no evidence any more: the model writes it. The key is retired
  (a warning).
- A path of the approval must be the same path as a whole token (after normalization: slashes, drive letter, case on
  Windows), not a substring: `arm.stl` no longer matches `forearm.stl`. Parent folders, `.`, `..`, `~`, masks,
  variables and roots are never approved.
- The assistant message counts only when the path is on a line that asks about deleting or overwriting it.
- A negation in the owner's prompt (no, not, don't, never) cancels the approval. `delete`, `удали`, `удаляй` are no
  longer approval words (they name the action; "delete the debug print" is no yes to a deletion).
- `guard.owner_approved_bypass` defaults to `false`: the marker is ignored until a project switches the key on.
- Command parsing sees inside compound statements and brace blocks: `if ...; then`, `for ... do`, `while`, `else`,
  `until`, `!`, `function`, `case`, `{ ... }` and PowerShell `if (...) { }`, `try { } catch { }`, `foreach (...) { }`.
  Hard bans (git rewrite, `--no-verify`, recursive deletion, model files) apply to the commands inside them.
>
## 0.10.26

- `ladder.class_start` values must be whole numbers. A string, `null` or a float is a config error (the notice names the
  value and the defaults apply), and the guard of `.claude/orchestra.json` refuses such an edit with a text that names
  the class. Before, the guard stayed silent and the ladder hook crashed on import.
- The ladder journal is changed under a lock: `close`, `start`, `collect` and the Stop collection read and write the
  journal inside the same lock as the hook appends. Parallel calls no longer drop rows.
- `diagnostic-evidence.py` also checks the final answer of a subagent (SubagentStop), as it does the main reply.
- The Stop loop mark is kept per agent (`agent_id` is part of the flag name): a subagent's block no longer silences the
  main session's check on a repeat Stop in the same session.
- The cold reader's prompt reminder needs a writing request or an audience phrase ("for the team"). A topic noun alone
  ("open the document", "the error message") no longer triggers it.
- Removed config keys that nothing read: `project.name`, `project.worktrees_parent`, `paths.guidance_file`,
  `ladder.task_line`, `queue.slot_check_seconds`, `machines.night_hours`, `orphans.cpu_dead_minutes`. A file that still
  has them gets the "unknown keys" notice once per session.
- `part_done_nudge.py` also runs on PowerShell. `hook_placement.py` and `post_edit_check.py` also run on MultiEdit,
  which their code already handles.

## 0.10.25

- New Stop hook `hooks/impl/deferral_guard.py` (switch `guard.deferral_check`, default `true`). In an orchestrator
  session, when the last reply defers a task (`guard.deferral_words`, regular expressions) with a task number on the
  same line and no reason on that line (a file path, "shared file", a dependency such as "depends on #N"), the stop
  is blocked once. The check runs only while fewer than `guard.parallel_min` (6) executor attempts are running.
- The orchestrator skill states the rule: defer a task only with a named reason, otherwise launch it now.

## 0.10.24

- Default approval words now include English `approve` and `approved` next to `yes`, `ok` and `delete`, and the
  Russian words. The default of `guard.owner_approved_bypass` stays `true`.

## 0.10.23

- The `# owner-approved` marker works, with evidence. It lifts the model-file and recursive-delete bans, the ask
  decisions and an own-test registry write, but only when the owner's last prompt is at most
  `guard.owner_approval_minutes` (30) old, contains an approval word (`guard.owner_approval_words`), and every path of
  the action occurs verbatim in that prompt, the assistant message before it, or `guard.owner_questions_file`
  (`morning.md`). Without the evidence the marker does nothing. New module `hooks/impl/owner_approval.py`.
  `guard.owner_approved_bypass` now defaults to `true` (the switch of the evidence rule).
- Edit and Write of `own-test-files.txt` are allowed when the owner's evidence names every added path. Other protected
  settings stay owner-only. The refusal text no longer advises a marker that an Edit cannot carry.
- `sed -i` over a file: only the file words are checked. A `*` inside the sed script (markdown bold) is no mask.
- Unknown-key notices for `heavy_local.*` (read by project hooks) and `project.*` are not errors. Other notices print
  once per session (`doctor.py --hook` clears the mark at session start), not on every command.

## 0.10.22

- `guard.interpreter_writes` (default `true`): the ask rule for an interpreter writing a tracked git file can be
  switched off. `false` - the rule is silent. Documented in the config template and the README.
- The model ladder text in the compaction hook no longer names a private project path; it refers to the project's
  ladder rules and the plugin README.

## 0.10.21

Final public audit fixes:

- Interpreter writes into tracked git files are asked about, not run silently: `python` heredocs or `-c` with
  `open(..., 'w')` / `Path(...).write_*`, `node -e` with `fs.writeFileSync` / `appendFileSync`, and `pwsh -c` with
  `Set-Content` / `Out-File`. The check is on by default (no key) and returns "ask" (deny in bypass mode). Writes to
  `output/`, the temp folder and untracked files pass. Reads pass.
- `limitwake.py` is off by default (`limitwake.enabled`), reads and wakes only the sessions of the current project,
  and passes the session names to the wake-up prompt as a JSON list.
- Skills, README and two hook keyword lists no longer use wording from a private project (folder names, rules-folder
  paths, domain words). Matching of incident and infrastructure questions is otherwise unchanged.

## 0.10.20

Behaviour fixes from the public audit (part 8):

- `context_guard.py` finds the agent when the message is addressed by its name: the id is taken from the main session
  journal (the Agent call with that `name` and its launch result). Before, a name bypassed the context limit.
- The orchestrator mark of a session is kept in the state file (`transcript.mark_orchestrator`), set by a Skill call of
  the orchestrator or an Agent launch with a `LADDER:` line. A Skill call older than the 4 MB journal tail no longer
  hides the role at compaction.
- The `same agent:` waiver is accepted only from the owner's prompt: a new UserPromptSubmit entry
  (`context_guard.py prompt`) arms one allowed send. The same line in the model's own message does not count.
- The `LADDER-OVERRIDE:` reason is read from the owner's last message only. A line the model wrote into its Agent prompt
  no longer lifts the class start rule.
- The auto-update hint names `DISABLE_AUTOUPDATER` when that environment variable turns plugin updates off.
- `scripts/memguard.ps1` kills only processes that descend from this project's commands, and masks values after `=` and
  after token/secret/password/key words in the logged command line.
- Behaviour tests run each hook through its own input (JSON on stdin) in `tests/test_audit_part8.py`.

## 0.10.19

Behaviour fixes from the public audit (the last part of the list):

- The compact gate is released by a Read only for the plugin's own `skills/orchestrator/SKILL.md`. A file with the same
  path tail written by the model no longer clears the mark.
- A leave-taking phrase ("до утра", "good night") switches the presence mode to away only when it opens or closes a
  short message. A work instruction that contains the phrase in the middle keeps the mode.
- Hook state has one folder rule (`config.state_dir()`) in all hooks. Files not written for 30 days are removed once per
  session start (`doctor.py --hook`).
- The auto-update hint also reads `known_marketplaces.json` next to the settings files.
- `class_start_guard.py` is registered for `MultiEdit` (its code already handled it; `hooks.json` did not match it).
- The README hook table lists `tts_cleanup.py` and the `class_start_guard.py` matcher is corrected.
- `limitwake.py` skips session names that are not plain text before they reach the wake-up prompt.
- Test fixtures use neutral ids (`task=101`...) instead of private task numbers.

## 0.10.18

- Code comments, docstrings and test names no longer carry private task numbers or dates. Three test files were
  renamed to match: `test_ladder_audit_fixes.py`, `test_audit_tail_findings.py`, `test_owner_choice.py`.
- Test data that uses ids as values (ladder fixtures) is unchanged; it does not name a task.

## 0.10.17

- Hook state (the ladder, presence, self-learning and the other state files) without `CLAUDE_PLUGIN_DATA` is kept in
  `~/.claude/plugins/data/orchestra-kit`, one folder for all hooks. It was `TMPDIR` or `/tmp`, a shared folder.
- The self-learning write check ignores redirections to descriptors and `/dev/null` (`2>&1`) and words inside quotes:
  a read-only turn is no longer reported as "changed files".
- Keys under `project.` in `orchestra.json` belong to the project and are not reported as unknown. The unknown-key
  message keeps only letters, digits and `. _ -` of each name (40 characters at most).
- The `language` key is removed: no hook read it.
- Presence: a long run in bypassPermissions is denied through `guard_decision.verdict`, not left as a native `ask`.
- The scheduler installer does not replace a job that does not run the plugin's launcher (`watchd-*.ps1`).
- The guard message and a code comment no longer name a date of a private incident.
- Ladder and queue code comments no longer name task numbers; README examples use neutral ids.

## 0.10.16

- The request ledger prints its output as ASCII and UTF-8 CLI output.
- Stop-hook and ledger tests no longer depend on state left by earlier runs. The ledger shell wrapper is tested under
  Git Bash on Windows.
- The test workflow also runs on `fix/` branches.
- Skills and README name the scripts through the plugin folder, not the repository root.
- `scripts/vm.sh` refuses a machine address that starts with `-`.
- The unused `language` key is removed from the README.
- The compact gate, the class start guard and the plugin stale hook are documented as switch-less.

## 0.10.15

- CI annotates each failed pytest test with an error line (`scripts/ci_annotate.py`).

## 0.10.14

- The remote machine script is not run from the project. `orphans.py` calls `vm.sh status` only when the owner sets
  `ORCHESTRA_VM_SCRIPT` (path to the plugin's `scripts/vm.sh`) in the user settings `env`; a copy in the project is
  never run.
- `vm.sh`: the work folder comes from `VM_WORK_WIN` / `machines.build_user_dir` (no fixed `C:/work`), and the Rust
  crate built for a workspace is the setting `VM_RUST_CRATE` (default `rust/supporter_rs`).
- The ladder refusal for a model outside haiku, sonnet, opus (for example `fable`) says how to allow the launch:
  the owner names the model in their own last message. Covered by `tests/test_ask_on_user_order.py`.
- Some comments in `deletion.py`, `guard.py` and `post_edit_check.py` no longer name private task numbers (the
  rest of the list is still open).
- GitHub Actions in `tests.yml` are pinned to full commit SHAs.

## 0.10.13

- Stop loop guard is per hook. `stop_hook_active` is shared by all Stop hooks, so one block silenced the checks of
  the others. Now each hook marks its own block (`config.stop_block_mark`) and skips a repeat Stop only when it
  blocked the previous one (`config.stop_loop_skip`). A new turn clears the marks. Covered by
  `tests/test_stop_loop_guard.py`.
- Matchers no longer name `MultiEdit` (not a Claude Code tool): `Write|Edit` only.
- `hook_placement.py` timeout raised from 3 to 10 seconds (measured 0.26-2.03 s, a busy machine timed out silently).
- `after_compact.py` and `presence.py` import with `from __future__ import annotations`: Python 3.9 no longer fails
  at import (the README asks for 3.10+; 3.9 is still not supported for the whole plugin).
## 0.10.12

- Command guard parses commands into words (new `hooks/impl/cmdparse.py`): quotes are removed, `sh -c`, `bash -c`,
  `eval`, `cmd /c`, `powershell -Command` and `ssh host '...'` are parsed one level deeper, `$( )` and backticks too.
  The checks run on those words, not on regular expressions over the raw text. Parsing is linear in the length.
- Recursive deletion is recognised in every spelling: `rm -r -f`, `rm -R`, `rm --recursive`, `rm -vrf`,
  `Remove-Item -Recurse` (and abbreviations `-Rec`, `-r`), `rd /s`, `del /s`. Only the allowed roots pass.
- Hook skipping: `--no-verify`, `--no-post-rewrite` (abbreviations too) and `git commit -n` are found through wrappers
  and quotes. A variable or a substitution in a hook-running git command is refused.
- Git: `git.exe` and quoted `"git"`, abbreviated long options (`--har`), clustered short options (`-fu`, `-fdx`),
  `checkout -f`, `switch -f`, `restore :/`, `reset --merge`, `--keep`, `branch -fD`, `+refspec`, `--mirror`.
  A git alias is checked by its value. The abort and continue options of the rebase command are allowed.
- Text is no longer a command: `git commit -m "... --no-verify ..."`, `grep 'git push --force'` and `echo` pass.
- Model files: any writing command counts (`truncate`, `tee`, `dd`, `install`, `unlink`, `sed -i`, `curl -o`,
  `ln`, `rsync`, inline `python -c` / `powershell -c` with a write). Masks, quotes, variables and `..` are resolved
  before the exemption check; a copy reads its source freely and is checked by its destination only. Protected
  folders (`hooks.protected_dirs`) refuse everything inside them.
- Endless streams: `/dev/zero`, `/dev/urandom`, `/dev/random` without a limiter are refused in any command (`grep`,
  `xxd`, `dd`, `cat < /dev/zero`, after a comment). `yes` is refused unless its receiver is a package manager or
  `head`.
- Disk and reboot: after `&`, `shutdown -h`, `dd of=/dev/...`, `> /dev/sd...`, `\\.\PhysicalDrive` are refused.
- Performance: a command over 65536 characters is refused without parsing; the guard hook has a 20 s timeout.
- Tests: `tests/test_guard_entry.py` sends commands through the hook's own input (JSON on stdin), 92 cases, and checks
  that a 10 000-character line runs in under a second.
- CI: the workflow has `permissions: contents: read`. Actions are still pinned by tag (not by SHA).

## 0.10.11

- Ladder journal: parallel PostToolUse[Agent] hooks no longer lose records. A record is appended under a lock folder
  (`attempts.jsonl.lock`, stale after 30 s) instead of read-all, append, replace. Eight launches in one message give
  eight lines and no temp files.
- Ladder journal: a broken line is skipped with a warning on stderr; the other lines are read. Before, one broken line
  switched off the start check, the prompt check and the close-time record.
- Ladder stop block: the close command names the plugin's `run.sh` by absolute path. Before, it named
  `.claude/hooks/py.sh`, which exists only in the author's project (exit 127 elsewhere).
- Class start guard: the flat key `"ladder.class_start"` counts (the higher start wins); a broken old file counts as
  no starts; a broken new file is denied (it would drop the starts); the path matches in any letter case.
- Protected settings: Edit/Write of `orchestra.json`, `delete-allow.txt`, `own-test-files.txt` and `presence.json` gives
  `ask` (deny in bypassPermissions), and a shell write to them (redirect, tee, sed -i, cp, mv, rm, Set-Content and
  similar) is blocked. The owner edits these files by hand.
- Recursive deletion allow-list: a dot next to a backslash (`.\.`, which bash reads as `..`) is refused. Case is folded
  on Windows only.
- Plugin staleness warning: the version in use is read from `installed_plugins.json`; the cache folders are the fallback.
  The hint says to run `/reload-plugins` (no window restart is needed).
- Open, not changed: the ladder has 15 steps for haiku, sonnet and opus only; a launch with `model=fable` is refused
  unless the owner names the model. Adding fable steps changes the ladder table - a decision for the owner.
## 0.10.10

- Ladder check is switchable: `ladder.enforce` (default `false`). With `false` the ladder only records attempts and
  refuses no launch; a project that wants the refusals sets `true` in `.claude/orchestra.json`. The refusal text no
  longer points at files of any particular project.
- Public cleanup: private names and personal paths are removed from hooks, tests and scripts (task numbers in comments
  are still to be removed); the
  template `templates/orchestra.json.example` is neutral (empty paths, no watchdog task, no health command).
- Plugin version is set only in `.claude-plugin/plugin.json` (the marketplace entry no longer repeats it).
- SECURITY.md no longer tells reporters to use a private channel that is not enabled yet.
- Shell scripts (`hooks/run.sh`, `scripts/*.sh`) are executable in git, so Linux and macOS runners can run them.
- README: the auto-update snippet is a valid JSON object; install scope and the hook-count note are corrected.
>
## 0.10.9

- Launcher (`hooks/run.sh`): an interpreter counts only if it really runs Python (the Microsoft Store stub `python3`
  exits 49 and prints nothing). The order is `ORCHESTRA_PYTHON` (set by the owner) -> `py` -> `python3` -> `python`,
  with Python 3.10+ preferred. The project's `.venv` is no longer used by default: a repository must not choose the
  interpreter that runs on every event.
- Guard hooks (`guard.py`, `deletion.py`, env and secret guards) answer with a PreToolUse deny and the reason when no
  working interpreter exists; before, they passed silently. Other hooks still exit quietly.
- The project check command (`project.check_command`) runs only when set in the owner's `~/.claude/orchestra.json`;
  a value in the repository's `.claude/orchestra.json` is ignored.
- `scripts/config.sh` uses the same interpreter order as `hooks/run.sh`.
- `scripts/lockq.sh`: numbers read from queue state files are reduced to digits before any arithmetic.
- Hooks: `SubagentStop` is registered for the evidence checks (diagnostic evidence, code claim evidence, secret in
  temp, disk space evidence), so executor reports are checked too.
- Tests: `tests/test_runtime_audit.py` runs the real launcher and hooks with the event JSON on stdin.
>
## 0.10.8

- Ladder hook, owner's choice: the line `LADDER-OWNER-CHOICE: <20+ characters>` now lifts only the model,
  effort and step checks (the pair is not one of the 15 steps, the step does not match the model and effort, the start
  is above the class start). The class must still be in the class list, `ladder.min_level` still applies, and the
  LADDER line is still required.
- Ladder hook, owner's named model: a model name counts as the owner's order only outside quotes («», "",
  '', ``), outside `<pasted_content ...>` blocks and outside quote lines (starting with `>`). The owner often pastes
  back a model's answer that names models; that is not an order. A name only in such text gives the plain deny.
- Test fix: the metadata test pinned the version 0.10.5; it now follows the plugin version.

## 0.10.7

- Request ledger (`hooks/impl/request_ledger.py`): in an orchestrator session every owner message that looks like a
  request (a verb of a request in Russian or English, or a question mark) is appended to `output/orchestrator/requests.jsonl`
  with the time, session id, the first 200 characters and `status: open`. Not recorded: task notifications, system
  reminders, pasted quotes of the model's answer, short replies without a request ("ok", "yes", "thanks").
- Closing: `bash <plugin>/scripts/ledger.sh close <id> --task <N> [--agent NAME] | --answered | --declined "why"`;
  `ledger.sh list` shows the open rows. The closing line is appended; the file is never rewritten. The hooks print the
  exact command with the plugin path.
- Stop: an open request older than `ledger.grace_min` (default 10) minutes blocks the end of the turn once, with the list
  and the close command (`stop_hook_active` is the loop guard). Silence when all are closed.
- SessionStart (startup, compact): the open rows go into the context of an orchestrator session.
- Config: `ledger.enabled` (default `true`), `ledger.file`, `ledger.grace_min`. Everything is fail-open.

## 0.10.6

- Ladder hook: when the owner's last message names the model of a refused launch (fable, opus, sonnet or haiku, any
  case; Russian forms too), the refusal of the model, effort, step or class start is no longer a silent deny. In a
  normal permission mode it is an `ask`: the owner sees a window and chooses. In `bypassPermissions` the docs show no
  window for a hook's `ask`, so the hook denies with a request for AskUserQuestion (options: run as the user said, run
  the ladder step, cancel). If the owner picks "run as the user said", the relaunch carries the line
  `LADDER-OWNER-CHOICE: <20+ characters>`; the hook accepts it only when an AskUserQuestion answer follows the owner's
  message in the transcript. Without a named model, a transcript read error, or `ladder.ask_on_user_order: false` -
  the deny stays as before. Task-notifications and system reminders are not the owner's message.
- Config: `ladder.ask_on_user_order` (default `true`).

## 0.10.5

- Auto-update hint: at session start (`doctor.py --hook`, not after a compaction) one line is shown when auto-update
  of the plugin's marketplace is off: in `additionalContext` for the model and in `systemMessage` for the person. The
  marketplace name comes from the cache path of the plugin (`plugins/cache/<marketplace>/...`). Auto-update is read
  from `extraKnownMarketplaces.<name>.autoUpdate` in `~/.claude/settings.json`, `.claude/settings.json` and
  `.claude/settings.local.json`; `true` in any of them, a broken file, or a switch `doctor.autoupdate_hint: false`
  mean silence. The settings are never written. The README starts with the switch ("Turn on auto-update").
- Compact gate: the compact mark is set only in an orchestrator session, that is when the transcript has a Skill call
  with `orchestrator` in the name or an Agent launch whose prompt starts with `LADDER:` (main session only). A plain
  chat after compaction is no longer blocked; no transcript or a read error - no mark. Reason: the 0.10.4 mark blocked
  every agent launch in any session that had been compacted.
- The gate's deny reason is in English (the plugin text is English).

## 0.10.4

- Compact gate: after context compaction the orchestrator must re-read its skill before it launches agents or sends
  messages. `after_compact.py` writes a mark `compact-gate/<session_id>.json` in the plugin state folder. The new hook
  `compact_skill_gate.py` (PreToolUse Agent and SendMessage, main session only - a subagent has `agent_id`) denies
  while the mark stands; PostToolUse Skill (name contains `orchestrator`) or Read of `skills/orchestrator/SKILL.md`
  removes it. Any error - allow. Reason: after the 0.10.2 reminder the orchestrator chose models by eye, outside the ladder.
- Compact recovery text now carries the model ladder table (steps 1-5 haiku, 6-10 sonnet, 11-15 opus, with efforts)
  and `ladder.class_start`, so the rules are in context without reading the file.
- README: an Updating paragraph (auto-update of third-party marketplaces is off by default; manual update command;
  `/reload-plugins` after an update).

## 0.10.3

- Ladder: a new guard `class_start_guard.py` (PreToolUse Write, Edit, MultiEdit) checks the edit of `.claude/orchestra.json`.
  A new class with a start above 1 is denied. A raised start of an existing class is denied unless the live journal has
  at least 3 escalated attempts of this class from a step below the new start. Lowering a start is always allowed. There
  is no override: the start is raised by the user, by hand outside Claude. Shell writes to the file stay with
  `guard.shell_repo_writes`. Reason: a project raised the starts of two new classes to 8 with no attempts, and nothing
  checked the edit of the config.
- Hooks: `plugin_stale.py` (PreToolUse Agent) warns once per session when the window runs hooks of an older version than
  the newest installed one: restart the window. The warning appears only from this version on. Reason: a window started
  at 01:13 kept the 0.10.0 hooks for hours after the 0.10.1 install, and nobody was told.

## 0.10.2

- Guard: a command that reads an unbounded stream (`tail`, `cat` or `tac` from `/dev/zero`, `/dev/urandom` or
  `/dev/random`, `yes`, or a device read in a pipeline) is denied unless the same pipeline bounds it (`head -c N`,
  `head -n N`, `dd ... count=N`). The reason names the replacement and `sleep 86400 | <command>` for holding stdin
  open. Quoted text and heredoc bodies are not treated as commands. Reason: `tail -f /dev/zero` in Git Bash allocated
  about 2.7 GB per second and exhausted the commit limit of a Windows machine within a minute.

## 0.10.1

- Ladder: `hook-pre` treated a launch without `run_in_background` as foreground and let it through. Claude Code does
  not send that key in PreToolUse[Agent] in every session, so 0.10.0 checked nothing in a live session. Now only an
  explicit `run_in_background: false` is foreground; a missing key counts as background. `hook-post` uses the same rule.
- Ladder: the default of `ladder.exempt_agent_types` is the built-in helper types `Explore`, `Plan`,
  `claude-code-guide`, `statusline-setup` and `web-fetch` (were empty). A project list in `orchestra.json` replaces the
  default.

## 0.10.0

- Ladder: `hook-pre` checks every background agent, not only `general-purpose`. Before, an agent of another type
  (for example a custom executor type) without a `LADDER:` line was launched unchecked. The type `fork` stays
  unchecked for compatibility; new setting `ladder.exempt_agent_types` (default empty) lists further types to skip.
- Ladder: new setting `ladder.class_start` (class -> starting step). A launch above the class's starting step is denied
  unless the prompt names an escalated attempt of the same class (`prev=<attempt-id>`, the new step may be higher) or
  carries a line `LADDER-OVERRIDE: <reason, 20+ characters>`. The reason is stored in the attempt record as `override`
  and shown by `report`. A launch below the starting step is never refused.

## 0.9.3

- Guard: skipping git hooks is blocked. `--no-verify` (and `--no-post-rewrite`) on `git commit|merge|push|am|
  cherry-pick|revert|rebase`, and `git commit -n` (also clustered, such as `-anm`), including chains (`&&`, `;`, pipes),
  `git -C repo` and `git -c k=v` before the subcommand. Allowed: the flag inside quoted text or a heredoc, in
  `echo`/`grep`, after `--`, and the dry-run `-n` of `git clean|add|push`.

## 0.9.2

- Guard: overriding `core.hooksPath` is blocked, because it switches off every git hook (commit-msg, pre-commit)
  the same way `--no-verify` does. Blocked forms: `git -c core.hooksPath=...` (any value, any key case),
  `git --config-env=core.hooksPath=...`, `git config [--local|--global|--worktree] core.hooksPath <value>`,
  `git config --unset[-all] core.hooksPath`, and `GIT_CONFIG_PARAMETERS` / `GIT_CONFIG_KEY_<n>` naming hooksPath
  in the command. Reads (`git config --get core.hooksPath`, `git config core.hooksPath`) stay allowed.

## 0.9.1

- The heavy-run queue (`scripts/lockq.sh`) runs on Linux and macOS as well as Windows. Everything that differs between
  the systems moved into `scripts/lockq_plat.sh`: load (`/proc/stat` and `/proc/meminfo` on Linux, `top` and
  `vm_stat` on macOS, `pwsh` on Windows), process liveness, process tree and CPU time (`/proc` or `ps`), tree kill
  (stop all, then SIGKILL; `taskkill` on Windows), file times, listening port, priority. The memory cap
  (`memcap.py`) and the memory guard stay Windows-only.
- Fix: the queue treated a caller whose parent is pid 1 (a command run directly by `docker run`) as an orphan and
  dropped it. The orphan rule now compares with the parent recorded at queueing.
- New setting `machines.remote.commands`: the regular expression of commands that `lockq.sh run` sends to the remote
  build machine. The built-in list of one project's build scripts is gone; the default is `pytest`,
  `cargo build|test|clippy`, `npm [run] build|test`. Projects that relied on other names must list them.
- New `scripts/queue_selftest.sh`: a live scenario of the queue (real load, three parallel slots, exit code, watcher
  freeing a dead holder and killing a tree past its ceiling). CI runs it on Windows, Linux and macOS.
- `lockq_test.sh`: the duplicate-name case waits for the slot instead of a fixed 1.5 s.

## 0.9.0

### Breaking: model formats and program names now come from config

- `hooks.model_extensions` is empty by default (it used to list 3D-model formats), and the own-test deletion registry
  uses this list instead of its own hard-coded one. A project that relied on the old default must list the extensions
  itself, for example `"hooks": {"model_extensions": ["stl", "obj", "3mf", "lys", "lyt", "lymesh", "chitubox", "ctb"]}`.
- `presence.py` no longer knows any program names. Add yours to `presence.mass_programs` (names), `presence.mass_commands`
  (regular expressions) and, if needed, `presence.small_plan_script` / `presence.small_plan_ops`.
- The hook `port_waiver.py` is now `migration_rule.py`, key `hooks.migration_rule` (off by default; the old key
  `hooks.port_waiver` is still read). Its rule text, rule names and languages come from the `migration_rule` group
  (`text`, `rule_names`, `from_lang`, `to_lang`, `extra_patterns`); without them only the generic phrases
  ("migration deferred", "rule lifted") fire and the deny reason is neutral.
- Comments and docstrings no longer cite task numbers, dates or a private error journal.

### Other

- README: quick start, "why" paragraphs with real hook and report output, hook switch names, troubleshooting;
  requirements corrected (Python 3.10+; the heavy-run queue needs Windows with Git Bash and `pwsh`).
- Docstrings no longer cite private decisions, dates or error-journal files.
- The hooks run on Windows, Linux and macOS; CI runs the tests on all three. Line endings are normalized to LF
  (`.gitattributes`; `*.ps1` stay CRLF).
- Fix on Linux and macOS: the recursive-delete guard (allow list, own-test registry, secret-file scan) recognized only
  Windows-style absolute paths; POSIX absolute paths are recognized now.
- The `{tmp}` exemption of the shell-write guard compares real paths (macOS `/tmp` is a symlink to `/private/tmp`).
- Tests: the isolation fixture also redirects the cached `tempfile` folder, so a test repository under pytest's
  temp folder is not covered by the `{tmp}` exemption on Linux and macOS.
- Windows: the hook smoke test (`scripts/smoke_hooks.py`) and the remote-machine check (`scripts/orphans.py`) run Git Bash
  and not the WSL `bash.exe` from System32, which fails without an installed distribution. The choice is in
  `scripts/gitbash.py`: `CLAUDE_CODE_GIT_BASH_PATH`, then `bash` on PATH outside System32 and WindowsApps, then the Git
  for Windows folders.

## 0.8.0 - first public release

- Skills: orchestrator, executor, humanizer.
- Model ladder: attempt log, per-class reports, step enforcement on agent launch, context-size metrics.
- Shared queue for heavy runs (`scripts/lockq.sh`) with load-based slots and a watcher.
- Protective hooks: destructive git, recursive deletes, protected models, environment and secret dumps, writes to
  tracked files from the shell, remote branch deletion.
- Evidence and writing hooks: diagnostic evidence, cold reader, humanizer guard, command evidence and others.
- `doctor` against hooks duplicated between a project and the plugin; hook placement check.
- Optional remote build machine helper (`machines.remote.enabled`); configurable extra hosts for the API secret
  echo guard (`api_secret_echo_guard.extra_hosts`).
- Project configuration in `.claude/orchestra.json` with environment overrides.
- Confidence labels: canon `CONFIRMED` / `INFERENCE` / `ASSUMPTION` (`INFERRED` / `ASSUMED` are synonyms); the Russian
  forms are always accepted.
- The ladder report folds the legacy Russian "user/other" category into the English one.
- Executor report format is English; the Russian status words, fields and "Where we stopped" heading are accepted as synonyms.
- Default `language` is `en`; CI workflow, `CONTRIBUTING.md`, `SECURITY.md`, issue and pull request templates.

## 0.1 - 0.7

Internal development.
