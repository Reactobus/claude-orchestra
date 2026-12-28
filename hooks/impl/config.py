#!/usr/bin/env python
"""Parser of the project's `.claude/orchestra.json` - the only place where the plugin reads project values.

Value order: environment variable ORCHESTRA_<KEY> (override, for tests and one-off runs)
-> project file -> default value. The key is a dotted path (`queue.slots.cpu_max_pct`); in the variable the dots
become `_` and the letters are upper-case (`ORCHESTRA_QUEUE_SLOTS_CPU_MAX_PCT`).

Configuration errors do not stop the hooks (0.7.3): an unknown key or group is ignored, a wrong type of a known key
is replaced by the default for that key, broken JSON - all default values. All of this is one line of warning on
stderr. Loud check: `config.py check` (exit code 1), doctor at session start, `load(strict=True)` (ConfigError).

CLI:
  python config.py get <key>      value: string/number/true|false; a list - line by line; a dict - JSON
  python config.py check          check the file, exit code 1 on error (unknown keys, types, broken JSON)
  python config.py keys           all keys with their default values
Project path: CLAUDE_PROJECT_DIR or the current folder.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

CONFIG_REL = Path(".claude") / "orchestra.json"

# key -> default value (the type is taken from the default)
DEFAULTS: dict[str, Any] = {
    "project.main_copy": "",                 # empty - the project folder (CLAUDE_PROJECT_DIR)
    "project.health_command": "",            # health-pass command for the self-learning reminder; empty - no reminder
    "project.changelog_file": "",            # empty - no changelog reminder
    "paths.state_dir": "output/orchestrator",
    "paths.board": "output/orchestrator/board.md",
    "paths.tasks_dir": "Tasks",
    "paths.task_registry": "Tasks/README.md",
    "git.work_branch": "",                   # 0.10.66 (task 910): name of the project's work branch (merged into it counts as merged, like origin/main); empty - the file below, then branch.txt next to paths.board; invalid - main
    "git.work_branch_file": "",              # 0.10.66: file whose first line is the work branch name; empty - branch.txt next to paths.board when it exists
    "paths.errors_dir": ".claude/errors",
    "paths.ladder_dir": "docs/ladder",
    "ladder.classes_file": "docs/ladder/classes.md",
    "ladder.min_level": {},                  # {"class": minimum step}, e.g. {"support-quality": 13}
    "ladder.class_start": {},                # {"class": starting step}; a class missing here starts at step 1; a higher step needs prev=<escalated attempt> or LADDER-OVERRIDE
    "ladder.exempt_agent_types": ["Explore", "Plan", "claude-code-guide", "statusline-setup", "web-fetch"],  # built-in helpers the ladder hook does not check; a project list replaces it
    "ladder.task_ref_regex": r"(?i)\b(task|задача|задачи)\s*[:#]?\s*\d{2,}",  # a prompt that names a task number is checked even for an exempt type (0.10.47)
    "ladder.transcript_dirs": [],            # 0.10.58 (task 807): extra projects folders of other accounts (e.g. a second config folder's projects); the collector searches them after ~/.claude/projects; empty - only the default
    "ladder.enforce": True,                 # refuse background executors without a valid LADDER line (hook-pre); True by default since 0.10.62 (task 893); false - only the accounting
    "ladder.context_warn_tokens": 300000,    # agent context peak above which report writes "context bloated"
    "ladder.ask_on_user_order": True,        # the owner named the model in their last message and the ladder refuses it: ask (not a silent deny)
    "ladder.accept_checks": True,            # close --outcome accepted needs --check "<requirement> => <evidence>": one per owner request of the task (ladder.py)
    "ladder.check_empty_words": ["done", "ok", "готово", "проверено", "agent report", "отчёт агента"],  # evidence refused as not a proof (compared without case)
    "ledger.enabled": True,                  # request ledger: owner requests of an orchestrator session are recorded and must be closed (request_ledger.py)
    "ledger.file": "output/orchestrator/requests.jsonl",  # append-only JSONL of the requests; relative - from the project folder
    "ledger.grace_min": 10,                  # an open request older than N minutes blocks the end of the turn once
    "ledger.work_verbs": ["сдела", "сравн", "провер", "протестир", "добав", "исправ", "почин", "запуст", "залей", "постав", "убер", "подключ", "обнов", "замер", "расстав", "compar", "test", "fix", "add", "run", "make", "check"],  # cyrillic-ok: Russian verb roots of work in a request (0.10.71); a Cyrillic root matches inside a word, a Latin one at its start; --answered is refused on them
    "paths.open_items": "",                  # 0.10.71: the open registry (a table with the task number in the first column); empty - --task is not checked against it
    "after_compact.silent_minutes": 30,      # "agents" block after compaction: running without a journal entry for more than N minutes - "silent"
    "agent_watch.silent_minutes": 60,       # agent_watch.py: journal unchanged for N minutes - "silent" (also a line in alerts.log)
    "agent_watch.running_hours": 3,          # agent_watch.py: an attempt running without an end for N hours
    "agent_watch.repeat_minutes": 15,        # agent_watch.py: at most one line per agent in N minutes
    "hooks.agent_watch": True,               # UserPromptSubmit, SessionStart: AGENT CHECK lines for silent, long-running, bloated agents
    "hooks.protected_dirs": [],              # folders where models are read-only (empty - only output/ and tests/fixtures)
    "hooks.model_extensions": [],            # extensions of read-only files (without the dot), e.g. ["stl", "obj"]; empty - no such protection
    "hooks.model_exempt_dirs": ["output", "tests/fixtures"],
    "hooks.delete_allow_file": ".claude/hooks/delete-allow.txt",
    "hooks.own_test_registry": "",           # registry of own test files; empty - <paths.state_dir>/own-test-files.txt
    "hooks.own_test_zones": [],              # folders where files the agent creates count as its own (0.10.48); the project sets them in orchestra.json; empty - nothing
    "hooks.own_test_extensions": [],         # extensions of such files (without the dot), e.g. ["stl", "blend", "png"]; empty - no zone files
    "hooks.own_test_forbidden": [],          # roots the registry does not accept (user models); the project sets its own paths in orchestra.json (plugin default - empty)
    "orphans.stop_check": True,              # orphan_stop.py (0.10.50): Stop of the orchestrator is blocked by an idle working copy with work and no live agent or owner-wait line on the board; false - silent
    "orphans.stop_idle_min": 360,            # orphan_stop.py: a copy with work counts as abandoned after this many minutes without movement
    "stale_stop.check": True,                # 0.10.54: stale_stop.py - Stop of the orchestrator is blocked by a running ladder attempt whose agent has finished (or that is old with no live agent) and by an unmerged origin branch that nothing covers; false - silent
    "stale_stop.ladder_hours": 6,            # stale_stop.py: a running ladder attempt without a live agent counts as stale after this many hours
    "artifacts.roots": [],                   # folders where the agent may record its test artifacts (artifacts.py); absolute or from the project; empty - nothing is recorded
    "artifacts.reference_check": [],         # argv that finds references to an artifact: exit 0 - none; {path} (forward slashes), {path_alt} (JSON-escaped backslashes), {name} (last part of the path, the job id); empty - nothing is removed
    "artifacts.test_roots": [],              # folders of the agent tests: a question about deleting them is blocked (artifact_question.py)
    "hooks.agent_test_dirs": [],             # 0.10.52: templates of the agent's test folders, e.g. ["C:/work/agent-tests/<N>"]; <N> is one folder name; a recursive delete of exactly such a folder needs no yes; empty - nothing
    "hooks.artifact_question": True,         # Stop: a reply asking to delete own test artifacts is blocked (artifact_question.py)
    "queue.slots.cpu_max_pct": 80,
    "queue.slots.mem_max_pct": 70,
    "queue.watchdog_task": "",               # Task Scheduler job name of the watchdog; empty - do not install the job
    "queue.stall_min": 20,                   # run --progress: the output did not change for N min - the tree is killed as a hang (LQ_STALL_S)
    "limitwake.enabled": False,              # wake-up of sessions stopped by an account usage limit (scripts/limitwake.py); off by default, reads only this project's session logs
    "stallwake.enabled": False,              # stall watch over the orchestrator's agents (scripts/stallwake.py): silent or not processed; off by default
    "stallwake.silent_minutes": 40,          # stallwake.py: agent journal unchanged for N minutes while running - "silent"
    "stallwake.alarm_minutes": 30,           # stallwake.py: at most one alarm (alerts.log + wake-up of the orchestrator) per N minutes
    "stallwake.background_minutes": 120,    # stallwake.py: an agent with a background Bash/Monitor still open is "waiting background" (no alarm) up to N min
    "stallwake.vm_script": "",              # stallwake.py: vm.sh to poll for jobs on the build machine (`vm.sh jobs`); empty - no VM check
    "stallwake.vm_repo": "",                # stallwake.py: the project's main copy - CLAUDE_PROJECT_DIR for vm.sh (output/orchestrator/compute.json)
    "stallwake.vm_machines": ["dev04", "tjs"],  # stallwake.py: one `vm.sh jobs` per machine, VM=<name>
    "stallwake.vm_poll_minutes": 10,        # stallwake.py: at most one `vm.sh jobs` call (one SSH call, 20 s timeout) per N minutes
    "stallwake.vm_job_minutes": 60,         # stallwake.py: a job on the machine older than N min and without a log write for vm_log_minutes - "hung on VM"
    "stallwake.vm_log_minutes": 30,         # stallwake.py: the job log (<ws>\output) unchanged for N min (no log: the job age counts)
    "machines.build_host": "",               # SSH name from ~/.ssh/config; empty - no remote machine
    "machines.build_user_dir": "",
    "machines.remote.enabled": False,        # poll the remote build machine (orphans.py, vm.sh status); off - do not poll
    # extended regex of commands that lockq.sh run sends to the remote build machine (only when one is configured); empty - none
    "machines.remote.commands": "pytest|cargo[[:space:]]+(build|test|clippy)|npm[[:space:]]+(run[[:space:]]+)?(build|test)",
    "page.port": 0,                          # 0 - no project page
    "orphans.idle_minutes": 60,
    "doctor.autoupdate_hint": True,          # SessionStart: one line when auto-update of the plugin's marketplace is off; false - silent
    # --- package 1 hooks (0.6.0): on by default; to disable - false in hooks.<name>
    "hooks.humanizer_guard": True,           # text for people - via the humanizer skill (Artifact, Docs, browser, ```markdown)
    "hooks.cold_reader": True,               # text for others without correspondence traces (curse of knowledge)
    "hooks.clock": True,                     # [clock] line with the current time (UserPromptSubmit, PostToolUse)
    "hooks.code_claim_evidence": True,       # (CONFIRMED) from reading code without a run - block on stop
    "hooks.env_dump_guard": True,            # printing environment variables without an exact list of keys
    "hooks.allow_guard": True,               # a subagent runs `lockq.sh allow` (one-time heavy-run permission: orchestrator only)
    "hooks.secret_file_dump_guard": False,   # printing a file with secrets in full; off by default (false positives on reading a token into a variable)
    "hooks.api_secret_echo_guard": True,     # curl with a secret and printing the response body / headers
    "hooks.secret_in_temp": True,            # a reply advises putting a secret into a temp folder
    "hooks.post_edit_check": True,           # syntax of the edited file + project.check_command
    "hooks.start_work_scope": True,          # "let's start" after a discussion - reminder not to edit without a plan
    "hooks.error_logger": True,              # an acknowledged error without an entry in the error journal - block (self_learning)
    "hooks.diagnostic_evidence": True,       # evidence protocol: UserPromptSubmit and Stop
    "hooks.self_learning": True,             # Stop: self-learning checklist (docs, health, "Where we stopped")
    "self_learning.watch_paths": [],         # paths/masks relative to the project root; without a git repository: a turn that wrote such a file - block
    "evidence.labels": ["ПОДТВЕРЖДЕНО", "ВЫВОД", "ПРЕДПОЛОЖЕНИЕ", "CONFIRMED", "INFERENCE", "INFERRED", "ASSUMPTION", "ASSUMED"],  # confidence labels in brackets (diagnostic-evidence): a claim with a label - passes; canon CONFIRMED / INFERENCE / ASSUMPTION, INFERRED / ASSUMED are synonyms, Russian always accepted
    "clock.utc_offset": "",                  # empty - the local system time; otherwise an offset, e.g. "+4" or "-5:30"
    "clock.city": "",                        # city label in the [clock] line; empty - no label
    "clock.interval_minutes": 15,            # PostToolUse: at most once per N minutes within one turn
    "project.check_command": "",             # project check command after an edit (post_edit_check); empty - do not run
    # --- package 2 (0.7.0)
    "public_push.repos": ["reactobus/claude-orchestra"],  # owner/name of public repositories: a push there needs the main session's approval (public_push.py); the default is this plugin's public repo, so a project without the key is checked too (0.10.43); empty - silent
    "public_push.private_words_file": "~/.claude/orchestra-private-words.txt",  # owner's private words, one per line, outside the repository; a match in a push - deny; missing file - silent
    "clickup.list_id": "",                   # ClickUp list for recording a finished task (reminder text)
    "clickup.assignee_id": "",               # default assignee
    "clickup.rules_file": "",                # file with the recipe for writing to ClickUp; empty - no link
    "clickup.skip_folders": [],              # project folders that are not entered into ClickUp
    "publish_docs.shared_repos": [],        # top-level folders of shared repositories for colleagues (publish_docs_guard)
    "skill_advisor.rules": {},
    "guard.shell_repo_writes": False,        # 0.7.4: writing from the shell (sed -i, >, tee, Set-Content, open('w')) into tracked git files - deny; off by default
    "guard.shell_repo_writes_exempt": ["output", "{tmp}"],  # exception paths: prefixes (relative - from the project; {tmp} - the temp folder) and patterns with * ? [ (0.7.5: "*/.claude/errors", "**/.claude/errors/**")
    "guard.interpreter_writes": True,        # an interpreter (python, node, pwsh) writing a tracked git file asks the owner; false - the ask rule is silent
    "guard.allow_remote_branch_delete": False,  # 0.7.12: git push --delete and push :branch (deleting a branch on GitHub) - allow; denied by default, force-push is not affected
    "guard.owner_approved_bypass": False,    # the marker `# owner-approved` lifts a guard ban or ask ONLY with the evidence of owner_approval.py (recent yes in chat, paths named); false - the marker is ignored
    "guard.owner_approval_minutes": 30,      # the owner's approval counts while his last prompt is not older than this (owner_approval.py)
    "guard.owner_approval_words": ["yes", "ok", "approve", "approved", "да", "ок", "вправе", "разрешаю", "одобряю", "подтверждаю"],  # whole words of the approval in the owner's prompt
    "guard.archive_dir": "output/archive",   # 0.10.44: patch files of work saved before a drop (archive_evidence.py); relative - from the project folder
    "guard.archive_max_mb": 200,             # 0.10.63 (task 676): untracked files of one copy above this many MB are not archived before worktree remove --force
    "guard.live_copy_minutes": 30,           # 0.10.53 (task 676): `git worktree remove` of a copy with a file changed no earlier than N minutes ago is refused (guard.worktree_live); the archive does not lift it, the owner's yes naming the folder does
    "guard.reboot_hosts": [],                # 0.10.57 (task 841): hosts (address or user@address) whose reboot or shutdown over ssh the owner may lift by a yes naming the host (guard.py remote_reboot_host); empty - every reboot is refused
    "in_use.exempt": [],                     # in_use_guard.py: regular expressions of the command text that pass without an IN-USE line (own throwaway objects)
    "hands_off.allow": [],                   # hands_off.py: regular expressions (command text, file path or tool name) the orchestrator may do by hand, e.g. "^git merge --squash", "restart_own_server\\.sh"
    "hands_off.exempt_paths": [],            # hands_off.py: extra paths (relative - from the project) the orchestrator may edit besides the board, task files, output/ and the error log
    "hands_off.tracker_tools": [],           # hands_off.py: regular expressions of full MCP tool names that count as a tracker change (besides the built-in tracker servers)
    "guard.deferral_check": True,           # deferral_guard.py: a task deferred without a named reason (shared file, dependency) blocks the Stop of the orchestrator; false - silent
    "guard.parallel_min": 6,                 # deferral_guard.py: the check runs only while fewer executor attempts than this are running
    "guard.deferral_words": [r"очередь дальше", r"в очеред", r"\bпотом\b", r"следующим\b", r"после того как", r"\bqueue", r"\bnext up\b", r"\bup next\b", r"\blater\b", r"\bafter\b.{0,60}\b(finish|done|merge|complete|land)"],  # regular expressions of a deferral, any letter case
    "command_evidence.shell_langs": ["bash", "sh", "shell", "zsh", "console", "powershell", "pwsh", "ps1", "cmd", "bat", "batch"],  # code block languages that count as commands
    "command_evidence.command_patterns": [],  # extra regular expressions "line - command" (a RouterOS example - in README)
    "infra_question.doc_markers": ["docs", "CLAUDE.md", "README", ".claude/errors", "memory", "Tasks", "FINDINGS"],  # where to look for the answer before asking the owner
    "infra_question.infra_words": [],         # extra infrastructure words (regex), e.g. "stand|lab\w*"
    "commit_checklist.extra_lines": [],       # extra commit checklist items, in the project's own words               # rules for skill hints: {"id": {"skill", "why", "prompt": [...], "ext": [...], "command": [...], "code_edits": N, "sensitive_edit": true}}
    # --- 0.7.3
    "api_secret_echo_guard.extra_hosts": [], # regular expressions for service hosts that echo the token in an error (besides forgejo/gitea and the `Authorization: token` scheme)
    "cold_reader.extra_terms": [],          # own words from correspondence: [{"pattern": "<regex>", "why": "<text>"}], added to the built-in ones
    "command_evidence.check_text_blocks": False,  # ```text/txt/plaintext blocks with a command line are also checked as command blocks
    # --- where the hook belongs - the plugin or the project
    "hook_placement.enabled": True,          # switch; with empty lists below the hook is silent
    "hook_placement.project_markers": [],    # project markers: strings or regexes with the prefix "re:"; empty - the hook is silent
    "hook_placement.plugin_repo": "",        # plugin repository folder (to check the copy in hooks/impl/); empty - no copy search
    "hook_placement.forbidden_in_plugin": [],  # project markers that must not be in the plugin (hooks/impl, skills, README)
    # --- project-specific names are settings, not plugin code (defaults are empty)
    "presence.mass_programs": [],            # program names whose run without --only/--include-from asks the owner for confirmation (mass pass)
    "presence.mass_commands": [],            # extra regular expressions of mass-run commands, e.g. "tidy\.py\s+\S"
    "presence.small_plan_script": "",        # script whose run on a small plan file is not a mass pass; empty - no such exception
    "presence.small_plan_ops": 20,           # a plan of at most this many operations counts as small
    "migration_rule.text": "",               # reason shown on deny; empty - a neutral built-in text
    "migration_rule.rule_names": [],         # how the rule is named in chat, e.g. ["touched - migrated"]; empty - no name-based samples
    "migration_rule.from_lang": "",          # language/stack code is migrated from, e.g. "Python"; empty - "keep it on X" samples off
    "migration_rule.to_lang": "",            # language/stack code is migrated to, e.g. "Rust"; empty - "do not port to X" samples off
    "migration_rule.extra_patterns": [],     # extra regular expressions of waiver phrases (applied to normalized lower-case text)
}

# Hooks that are off by default (package 2, 0.7.0): enabled with true in the project's hooks.<name>.
OPT_IN_HOOKS = (
    "copyable_block", "disk_space_evidence", "clickup_offer", "clickup_milestone", "skill_advisor",
    "publish_docs_guard", "command_evidence", "infra_question_docs_first", "commit_checklist",
    "staged_json_guard", "fix_revert_check", "migration_rule",
    "context_guard", "part_done_nudge",  # guard against a bloated agent context
    "hands_off",  # 0.10.60 (task 864): the orchestrator session does not change systems with its own hands
    "in_use_guard",  # 0.10.61 (task 864): a stop, shutdown or access removal needs an IN-USE line (in_use_guard.py); off until the project switches it on
)
for _name in OPT_IN_HOOKS:
    DEFAULTS[f"hooks.{_name}"] = False


DEFAULT_BRANCH = "main"
WORK_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


def work_branch(cfg: Config | None) -> str:
    """0.10.66 (task 910): the project's work branch name, the second base of the merged check next to origin/main.
    Order: git.work_branch; else the first line of git.work_branch_file (relative - from the project); else branch.txt
    next to paths.board when that file exists. A missing file, an empty value, a name with spaces or other characters
    outside [A-Za-z0-9._/-], a leading dash or `..` - DEFAULT_BRANCH (main). Never raises."""
    if cfg is None:
        return DEFAULT_BRANCH
    try:
        name = str(cfg.get("git.work_branch") or "").strip()
        if not name:
            if str(cfg.get("git.work_branch_file") or "").strip():
                path = cfg.path("git.work_branch_file")
            else:
                path = cfg.path("paths.board").parent / "branch.txt"
            if path.is_file():
                lines = path.read_text(encoding="utf-8").splitlines()
                name = lines[0].strip() if lines else ""
    except Exception:
        return DEFAULT_BRANCH
    if not name or name.startswith("-") or ".." in name or not WORK_BRANCH_RE.match(name):
        return DEFAULT_BRANCH
    return name


def merge_bases(cfg: Config | None) -> tuple[str, ...]:
    """0.10.66: the refs a branch may be merged into: origin/main, and origin/<work branch> when it is not main."""
    work = work_branch(cfg)
    return ("origin/main",) if work == DEFAULT_BRANCH else ("origin/main", f"origin/{work}")


class ConfigError(Exception):
    pass


_NOTICED: set[str] = set()  # one warning line per process and text


def _notice(msg: str) -> None:
    """Warning on stderr. Does not fail: if the console encoding cannot take the text (cp1251 etc.) it is escaped,
    otherwise the exception would break the hook (guard would then let the command through)."""
    if msg in _NOTICED:
        return
    _NOTICED.add(msg)
    try:
        print(msg, file=sys.stderr)
    except (UnicodeEncodeError, OSError, ValueError):
        print(msg.encode("ascii", "backslashreplace").decode("ascii"), file=sys.stderr)


def _extra_terms(key: str, raw: Any) -> list[dict[str, str]]:
    """cold_reader.extra_terms: a list of {"pattern": <regex>, "why": <text>}; a bad item - an error of the whole key."""
    import re

    if not isinstance(raw, list):
        raise ConfigError(f"{key}: expected a list of objects {{\"pattern\", \"why\"}}, got {raw!r}")
    out: list[dict[str, str]] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or not isinstance(item.get("pattern"), str) or not item["pattern"]:
            raise ConfigError(f"{key}[{i}]: needs an object with a non-empty string pattern, got {item!r}")
        if "why" in item and not isinstance(item["why"], str):
            raise ConfigError(f"{key}[{i}]: why must be a string, got {item['why']!r}")
        try:
            re.compile(item["pattern"], re.I | re.U)
        except re.error as exc:
            raise ConfigError(f"{key}[{i}]: regular expression failed to parse: {exc}") from exc
        out.append({"pattern": item["pattern"], "why": item.get("why") or "word from correspondence"})
    return out


def _class_starts(key: str, raw: Any) -> dict[str, int]:
    """ladder.class_start: {"class": starting step}; every step is a whole number. A bad value - an error of the whole
    key (the defaults apply and the notice names the value), so the ladder never sees a string."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{key}: expected an object, got {raw!r}")
    for cls, step in raw.items():
        if isinstance(step, bool) or not isinstance(step, int):
            raise ConfigError(f"{key}.{cls}: expected a whole number (the starting step), got {step!r}")
    return raw


VALIDATORS = {"cold_reader.extra_terms": _extra_terms, "ladder.class_start": _class_starts}


def _coerce(key: str, raw: Any, default: Any) -> Any:
    """Converts the value to the type of the default; on a mismatch - ConfigError."""
    if key in VALIDATORS:
        return VALIDATORS[key](key, raw)
    if isinstance(default, bool):
        if isinstance(raw, bool):
            return raw
        raise ConfigError(f"{key}: expected true or false, got {raw!r}")
    if isinstance(default, float):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ConfigError(f"{key}: expected a number, got {raw!r}")
        return float(raw)
    if isinstance(default, int):
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ConfigError(f"{key}: expected an integer, got {raw!r}")
        return raw
    if isinstance(default, str):
        if not isinstance(raw, str):
            raise ConfigError(f"{key}: expected a string, got {raw!r}")
        return raw
    if isinstance(default, list):
        if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
            raise ConfigError(f"{key}: expected a list of strings, got {raw!r}")
        return raw
    if isinstance(default, dict):
        if not isinstance(raw, dict):
            raise ConfigError(f"{key}: expected an object, got {raw!r}")
        return raw
    return raw


class Config:
    def __init__(self, project_dir: Path, values: dict[str, Any], source: str) -> None:
        self.project_dir = project_dir
        self._values = values
        self.source = source

    def get(self, key: str) -> Any:
        if key not in DEFAULTS:
            raise ConfigError(f"unknown key {key!r} (see templates/orchestra.json.example)")
        return self._values[key]

    def path(self, key: str) -> Path:
        """A path from a parameter: relative - from the project folder."""
        raw = str(self.get(key))
        p = Path(raw)
        return p if p.is_absolute() else self.project_dir / p


def hook_enabled(name: str) -> bool:
    """Whether the hook `name` is enabled (key hooks.<name>). A broken settings file - the default value; the error
    is shown by `config.py check`; a hook must not fail because of the settings (fail-open)."""
    key = f"hooks.{name}"
    default = bool(DEFAULTS.get(key, False))
    try:
        return bool(load().get(key))
    except Exception:
        return default


def state_dir() -> Path:
    """Folder of hook state outside the project and outside the plugin folder (survives plugin updates)."""
    base = os.environ.get("CLAUDE_PLUGIN_DATA")
    # Without CLAUDE_PLUGIN_DATA: a per-user folder under the home directory (not a shared temp folder).
    path = Path(base) / "state" if base else Path.home() / ".claude" / "plugins" / "data" / "orchestra-kit"
    path.mkdir(parents=True, exist_ok=True)
    return path


STATE_KEEP_DAYS = 30


def prune_state(days: int = STATE_KEEP_DAYS) -> int:
    """Delete state files (one per session and hook) not written for `days` days. Returns the count. Called once per
    session start; fail-open: any error - the files that were not removed stay."""
    removed = 0
    try:
        cutoff = time.time() - days * 86400
        for path in state_dir().rglob("*"):
            try:
                if path.is_file() and path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    except Exception:
        return removed
    return removed


def _stop_flag(name: str, data: dict) -> Path:
    # A subagent and the main session share session_id: the agent id keeps their marks apart.
    session = str(data.get("session_id") or "default")
    agent = str(data.get("agent_id") or "")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session)[:80]
    if agent:
        safe += "-" + "".join(c if c.isalnum() or c in "-_" else "_" for c in agent)[:80]
    return state_dir() / f"stop-{name}-{safe}.flag"


def stop_loop_skip(name: str, data: dict) -> bool:
    """Per-hook Stop loop guard. True: this hook blocked the previous Stop of this turn, so it stays silent now.

    stop_hook_active is shared by all Stop hooks and only says that some hook blocked. Each hook keeps its own
    mark: a repeat Stop (stop_hook_active true) is skipped only by the hook that blocked; the others check it.
    A new turn (stop_hook_active false) clears this hook's mark.
    """
    flag = _stop_flag(name, data)
    if not data.get("stop_hook_active"):
        try:
            flag.unlink()
        except OSError:
            pass
        return False
    return flag.exists()


def stop_block_mark(name: str, data: dict) -> None:
    """Record that this hook is blocking the current turn. Call right before the block is emitted."""
    try:
        _stop_flag(name, data).touch()
    except OSError:
        pass


def env_name(key: str) -> str:
    return "ORCHESTRA_" + key.replace(".", "_").upper()


def _flatten(data: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        full = f"{prefix}{k}"
        if isinstance(v, dict) and full not in DEFAULTS:
            out.update(_flatten(v, full + "."))
        else:
            out[full] = v
    return out


def _from_env(key: str, env: str, default: Any) -> Any:
    """Value of the environment variable ORCHESTRA_<KEY> converted to the type of the default."""
    name = env_name(key)
    if isinstance(default, bool):
        return env.lower() in ("1", "true", "yes", "да")
    if isinstance(default, float):
        try:
            return float(env)
        except ValueError as exc:
            raise ConfigError(f"{name}: expected a number, got {env!r}") from exc
    if isinstance(default, int):
        try:
            return int(env)
        except ValueError as exc:
            raise ConfigError(f"{name}: expected an integer, got {env!r}") from exc
    if isinstance(default, list):
        return [x for x in env.split(",") if x]
    if isinstance(default, dict):
        try:
            return json.loads(env)
        except ValueError as exc:
            raise ConfigError(f"{name}: expected a JSON object, got {env!r}") from exc
    return env


def inspect(project_dir: Path | str | None = None) -> tuple[Config, list[str], list[str]]:
    """Parse the settings without exceptions: (config, errors, warnings). Wrong values - default values.
    Errors: unknown keys, wrong type, broken JSON, wrong environment variable. Warnings: retired voice keys."""
    proj = Path(project_dir or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    path = proj / CONFIG_REL
    errors: list[str] = []
    warnings: list[str] = []
    raw_flat: dict[str, Any] = {}
    source = "defaults"
    if path.is_file():
        source = str(path)
        data: Any = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"broken JSON, all values default: {exc}")
        if not errors and not isinstance(data, dict):
            errors.append("the root must be an object, all values default")
            data = {}
        if isinstance(data, dict):
            raw_flat = _flatten(data)
    # The voice was removed in 0.5.0: tts keys in someone else's file - a warning, not an error
    retired = sorted(k for k in raw_flat if k == "tts" or k.startswith("tts."))
    if retired:
        warnings.append(f"keys {', '.join(retired)} are no longer supported (voice removed in 0.5.0), ignored")
        for k in retired:
            raw_flat.pop(k, None)
    # The questions file is no evidence of the owner's yes (the model writes it): the key is retired, a warning only
    if "guard.owner_questions_file" in raw_flat:
        raw_flat.pop("guard.owner_questions_file")
        warnings.append("key guard.owner_questions_file is no longer supported (the questions file is not evidence), ignored")
    # Hidden alias for configs written before the rename: machines.tjs.enabled -> machines.remote.enabled, the rest is
    # ignored. Not documented.
    if "machines.tjs.enabled" in raw_flat and "machines.remote.enabled" not in raw_flat:
        raw_flat["machines.remote.enabled"] = raw_flat["machines.tjs.enabled"]
    for k in [k for k in raw_flat if k == "machines.tjs" or k.startswith("machines.tjs.")]:
        raw_flat.pop(k, None)
    # 0.9.0: hooks.port_waiver renamed to hooks.migration_rule; the old key keeps its meaning when the new one is absent.
    if "hooks.port_waiver" in raw_flat:
        old = raw_flat.pop("hooks.port_waiver")
        raw_flat.setdefault("hooks.migration_rule", old)
    # Keys under `project.` belong to the project's own hooks (the plugin does not read them): not an error.
    unknown = sorted(k for k in raw_flat if k not in DEFAULTS and not k.startswith(PROJECT_OWNED_PREFIXES))
    if unknown:
        # Key names come from the project's file and can reach the model's context: keep letters, digits and . _ - only,
        # 40 characters each.
        shown = ["".join(c for c in k if c.isalnum() or c in "._-")[:40] for k in unknown]
        errors.append(f"unknown keys {', '.join(shown)} - ignored")
    values: dict[str, Any] = {}
    for key, default in DEFAULTS.items():
        raw = raw_flat.get(key, default)
        try:
            env = os.environ.get(env_name(key))
            if env is not None and env != "":
                raw = _from_env(key, env, default)
            values[key] = _coerce(key, raw, default)
        except ConfigError as exc:
            errors.append(f"{exc}; default value")
            values[key] = default
    return Config(proj, values, source), errors, warnings


# Keys of the project's own hooks (they read them, not the plugin): not an error here.
PROJECT_OWNED_PREFIXES = ("project.", "heavy_local.")


def _first_notice(msg: str) -> bool:
    """Once per session: the first hook that meets the same settings warning prints it; doctor --hook (SessionStart)
    deletes the mark. No state folder - print (fail-open)."""
    try:
        import hashlib
        path = state_dir() / "config-notice.txt"
        key = hashlib.sha1(msg.encode("utf-8")).hexdigest()
        if path.is_file() and path.read_text(encoding="utf-8").strip() == key:
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
        return True
    except Exception:
        return True


def load(project_dir: Path | str | None = None, strict: bool = False) -> Config:
    """Project settings. Does not fail (0.7.3): errors and warnings - one line on stderr; for wrong keys the default
    values apply. strict=True - ConfigError on any error (for checks)."""
    cfg, errors, warnings = inspect(project_dir)
    if strict and errors:
        raise ConfigError(f"{cfg.source}: " + "; ".join(errors))
    if errors or warnings:
        msg = (f"orchestra.json ({cfg.source}): " + "; ".join(errors + warnings)
               + " (check: bash <plugin>/scripts/config.sh check)")
        if _first_notice(msg):
            _notice(msg)
    return cfg


def _main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[1]
    if cmd == "check":
        # loud check: all errors and warnings, exit code 1 on error (hooks do not block on this)
        cfg, errors, warnings = inspect()
        for w in warnings:
            print(f"warning: {w}", file=sys.stderr)
        if errors:
            for e in errors:
                print(f"error: {e}", file=sys.stderr)
            print(f"orchestra.json: {cfg.source}: errors found: {len(errors)}", file=sys.stderr)
            return 1
        print(f"config ok: {cfg.source}")
        return 0
    try:
        cfg = load()
        if cmd == "keys":
            for k in DEFAULTS:
                print(f"{k} = {json.dumps(cfg.get(k), ensure_ascii=False)}")
            return 0
        if cmd == "get" and len(argv) == 3:
            v = cfg.get(argv[2])
            if isinstance(v, bool):
                print("true" if v else "false")
            elif isinstance(v, list):
                for x in v:
                    print(x)
            elif isinstance(v, dict):
                print(json.dumps(v, ensure_ascii=False))
            else:
                print(v)
            return 0
    except ConfigError as exc:
        print(f"orchestra.json: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
