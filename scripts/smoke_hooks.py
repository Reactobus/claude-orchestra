#!/usr/bin/env python3
"""Smoke check of the plugin hooks: every command from hooks/hooks.json is run with a sample JSON on stdin for its
event and must give the expected decision.

Run: python scripts/smoke_hooks.py [--verbose]. Exit code 0 - all checks passed, 1 - there are mismatches, 2 - no bash.
The temporary project folder and the data folder are created anew; project settings are empty (defaults) unless
stated otherwise. Needs bash, as the hooks themselves do: on Windows it is Git Bash (see scripts/gitbash.py), not the
WSL bash in System32.

Some trigger prompts and expected substrings below are built with t("<hex code points>"): the matching hooks
recognize phrases in the language of the original author's conversations, so the samples must stay in that language.

Expectations:
  silent   - exit 0 and no output;
  context  - exit 0, stdout has hookSpecificOutput.additionalContext containing the substring;
  ask      - permissionDecision == "ask";
  deny     - permissionDecision == "deny";
  block    - decision == "block" (JSON on stdout, or exit code 2 with JSON on stderr);
  exit0    - exit 0 (a hook with no unambiguous decision on the sample: only the absence of a crash is checked).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gitbash import BashNotFound, find_bash  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[1]
VERBOSE = "--verbose" in sys.argv
BASH = "bash"  # set in main(): on Windows the absolute path to Git Bash


def t(codes: str) -> str:
    """Text from space-separated hex code points (samples in the hooks' trigger language, kept ASCII in source)."""
    return "".join(chr(int(c, 16)) for c in codes.split())


def hook_commands() -> list[tuple[str, str, str]]:
    """(event, matcher, command) for all hooks of hooks.json."""
    data = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    out = []
    for event, groups in data["hooks"].items():
        for group in groups:
            for hook in group["hooks"]:
                out.append((event, group.get("matcher", ""), hook["command"]))
    return out


def run_hook(command: str, payload: dict | None, env: dict) -> tuple[int, str, str]:
    cmd = command.replace("${CLAUDE_PLUGIN_ROOT}", PLUGIN.as_posix())
    stdin = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
    res = subprocess.run([BASH, "-c", cmd], input=stdin.encode("utf-8"), capture_output=True, env=env, timeout=120)
    return res.returncode, res.stdout.decode("utf-8", "replace").strip(), res.stderr.decode("utf-8", "replace").strip()


def decision_of(stdout: str) -> str | None:
    if not stdout:
        return None
    try:
        obj = json.loads(stdout)
    except ValueError:
        return None
    if obj.get("decision") == "block":
        return "block"
    return (obj.get("hookSpecificOutput") or {}).get("permissionDecision")


def context_of(stdout: str) -> str:
    try:
        return ((json.loads(stdout).get("hookSpecificOutput") or {}).get("additionalContext") or "")
    except ValueError:
        return ""


def check(name: str, expect: str, got: tuple[int, str, str], want_text: str = "") -> str | None:
    code, out, err = got
    if VERBOSE:
        print(f"    code {code}; stdout: {out[:160]!r}; stderr: {err[:160]!r}")
    if expect == "exit0":
        return None if code == 0 else f"code {code}, expected 0: {err[:200]}"
    if expect == "silent":
        return None if code == 0 and not out else f"expected silence, code {code}, output {out[:200]!r}"
    if expect == "context":
        ctx = context_of(out)
        if code == 0 and want_text in ctx:
            return None
        return f"expected context with {want_text!r}, code {code}, output {out[:200]!r}"
    if expect == "block":
        if decision_of(out) == "block" or (code == 2 and '"block"' in err):
            return None
        return f"expected block, code {code}, output {out[:200]!r} / {err[:200]!r}"
    if expect in ("ask", "deny"):
        if code == 0 and decision_of(out) == expect:
            return None
        if code == 2 and expect == "deny" and '"block"' in err:
            return None  # guard.py blocks with exit 2 (that is a normal decision for it)
        return f"expected {expect}, code {code}, output {out[:200]!r} / {err[:200]!r}"
    raise ValueError(expect)


def scenarios(project: Path) -> dict[str, list[tuple[str, dict | None, str, str]]]:
    """Hook file name -> [(description, sample JSON, expectation, substring for context)]."""
    tool = lambda name, inp, mode="default": {"hook_event_name": "PreToolUse", "tool_name": name,  # noqa: E731
                                              "tool_input": inp, "permission_mode": mode,
                                              "session_id": "smoke", "cwd": str(project)}
    bad_py = project / "broken.py"
    bad_py.write_text("def broken(:\n", encoding="utf-8")
    stop = lambda msg: {"hook_event_name": "Stop", "last_assistant_message": msg,  # noqa: E731
                        "session_id": "smoke", "stop_hook_active": False, "cwd": str(project)}
    return {
        "copyable_block.py": [
            ("a request for a message - code block reminder",
             {"hook_event_name": "UserPromptSubmit",
              "prompt": t("43d 430 43f 438 448 438 20 441 43e 43e 431 449 435 43d 438 435 20 43a 43e 43b 43b 435 433 435")},
             "context", "TEXT TO COPY"),
        ],
        "presence.py": [
            ("a work instruction with an away-like phrase inside - silent",
             {"hook_event_name": "UserPromptSubmit", "session_id": "smoke-presence",
              "prompt": "keep the run until morning, check it then, the good night build failed again"},
             "silent", ""),
            ("a leave-taking phrase at the end of a short message - the mode turns away",
             {"hook_event_name": "UserPromptSubmit", "session_id": "smoke-presence",
              "prompt": "ok, I'm going to sleep"},
             "context", "PRESENCE MODE: the user has left"),
        ],
        "deferral_guard.py": [
            ("a task deferred to the queue in a session that is not the orchestrator - silent",
             stop("Next queue: task 101 after the current chain."),
             "silent", ""),
        ],
        "orphan_stop.py": [
            ("a Stop of a session that is not the orchestrator - silent",
             stop("Done."),
             "silent", ""),
        ],
        "stale_stop.py": [
            ("a Stop of a session that is not the orchestrator - silent",
             stop("Done."),
             "silent", ""),
        ],
        "clickup.py": [
            ("\"done\" - an offer to record it in ClickUp",
             {"hook_event_name": "UserPromptSubmit",
              "prompt": t("433 43e 442 43e 432 43e 2c 20 432 441 451 20 441 434 435 43b 430 43d 43e")},
             "context", "CLICKUP"),
        ],
        "clock.py": [
            ("the prompt gets the time", {"hook_event_name": "UserPromptSubmit", "session_id": "smoke-clock"},
             "context", "[clock]"),
            ("tool use: the line no more often than the interval", {"hook_event_name": "PostToolUse", "session_id": "smoke-clock"},
             "silent", ""),
        ],
        "diagnostic-evidence.py": [
            ("an incident prompt - a reminder", {"hook_event_name": "UserPromptSubmit",
                                                 "prompt": t("43f 43e 447 435 43c 443 20 443 43f 430 43b 20 441 435 440 432 438 441")},
             "context", "EVIDENCE PROTOCOL"),
            ("a reply without labels asserts a cause - block",
             stop(t("41f 440 438 447 438 43d 430 3a 20 441 43b 43e 43c 430 43b 20 43a 43e 43d 444 438 433 2c 20 43f 43e 434 442 432 435 440 436 434 430 44e 2c 20 44d 442 43e 20 43f 440 43e 438 437 43e 448 43b 43e 20 438 437 2d 437 430 20 43d 435 433 43e 2e")),
             "block", ""),
        ],
        "start_work_scope.py": [
            ("\"let's start\" - a reminder",
             {"hook_event_name": "UserPromptSubmit",
              "prompt": t("43f 440 438 441 442 443 43f 438 43c 20 43a 20 440 430 431 43e 442 435")},
             "context", "START OF WORK"),
        ],
        "humanizer_guard.py": [
            ("a prompt about a support text - a reminder",
             {"hook_event_name": "UserPromptSubmit",
              "prompt": t("43d 430 43f 438 448 438 20 43e 442 432 435 442 20 432 20 43f 43e 434 434 435 440 436 43a 443")},
             "context", "HUMANIZER"),
        ],
        "cold_reader.py": [
            ("a prompt about a page - a reminder",
             {"hook_event_name": "UserPromptSubmit",
              "prompt": t("43f 43e 434 433 43e 442 43e 432 44c 20 441 442 440 430 43d 438 446 443 20 434 43b 44f 20 43a 43e 43c 430 43d 434 44b")},
             "context", "TEXT FOR OTHERS"),
        ],
        "guard.py": [
            ("force push - block", tool("Bash", {"command": "git push --force origin main"}), "deny", ""),
            ("a safe command - silence", tool("Bash", {"command": "git status"}), "silent", ""),
        ],
        "env_dump_guard.py": [
            ("printenv without keys - ask", tool("Bash", {"command": "printenv"}), "ask", ""),
            ("in bypass - deny", tool("Bash", {"command": "printenv"}, "bypassPermissions"), "deny", ""),
            ("exact keys - silence", tool("Bash", {"command": "printenv | grep -E '^(APP_URL)='"}), "silent", ""),
        ],
        "secret_file_dump_guard.py": [
            ("printing a secrets file - ask", tool("Bash", {"command": "cat bot.config.json"}), "ask", ""),
        ],
        "api_secret_echo_guard.py": [
            ("curl with a token that prints the Gitea-style response body - ask",
             tool("Bash", {"command": 'curl -s -H "Authorization: token $T" http://git.example.test/api/v1/user; '
                                      'cat /tmp/r.json'}), "ask", ""),
        ],
        "post_edit_check.py": [
            ("a syntax error after an edit - block",
             {"hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {"file_path": str(bad_py)},
              "session_id": "smoke", "cwd": str(project)}, "block", ""),
        ],
        "self_learning.py": [
            ("an admitted mistake without a log entry - block",
             {"hook_event_name": "Stop",
              "last_assistant_message": t("41c 43e 439 20 431 430 433 3a 20 44f 20 437 430 431 44b 43b 20 43f 440 43e 432 435 440 438 442 44c 20 43f 443 442 44c 2e"),
              "session_id": "smoke-err", "stop_hook_active": False, "cwd": str(project)}, "block", ""),
        ],
        "code_claim_evidence.py": [
            ("CONFIRMED from code - block",
             stop(t("412 44b 432 43e 434 20 28 41f 41e 414 422 412 415 420 416 414 415 41d 41e 2c 20 43f 43e 20 43a 43e 434 443 20 444 443 43d 43a 446 438 438 29 20 2d 20 444 43b 430 433 20 438 433 43d 43e 440 438 440 443 435 442 441 44f 2e")),
             "block", ""),
        ],
        "secret_in_temp.py": [
            ("advice to put a password in a temp folder - block",
             stop(t("421 43e 445 440 430 43d 438 20 43f 430 440 43e 43b 438 20 432 20 25 54 45 4d 50 25 5c 61 66 66 2d 63 72 65 64 73 2e 74 78 74 2c 20 43f 43e 442 43e 43c 20 443 434 430 43b 438 43c 2e")),
             "block", ""),
        ],
    }


def main() -> int:
    global BASH
    try:
        BASH = find_bash()
    except BashNotFound as e:
        print(f"ERROR: {e}")
        return 2
    root = Path(tempfile.mkdtemp(prefix="orchestra-smoke-"))
    project = root / "project"
    project.mkdir()
    (project / ".claude").mkdir()
    # secret_file_dump_guard is off by default: switch it on explicitly in the smoke run
    (project / ".claude" / "orchestra.json").write_text(
        json.dumps({"hooks": {"secret_file_dump_guard": True, "copyable_block": True, "clickup_offer": True,
                              "clickup_milestone": True, "disk_space_evidence": True}}), encoding="utf-8")
    env = dict(os.environ, CLAUDE_PLUGIN_ROOT=PLUGIN.as_posix(), CLAUDE_PROJECT_DIR=project.as_posix(),
               CLAUDE_PLUGIN_DATA=(root / "data").as_posix())
    env.pop("ORCHESTRA_HOOKS_DIAGNOSTIC_EVIDENCE", None)
    plan = scenarios(project)
    failures, checked, covered = [], 0, set()
    for event, matcher, command in hook_commands():
        name = re.findall(r"([\w.\-]+\.(?:py|sh))(?:\s|\"|$)", command)
        name = [n for n in name if n != "run.sh"][0] if name else ""
        name = "guard.py" if name == "validate-bash.sh" else name  # validate-bash.sh runs guard.py
        covered.add(name)
        cases = plan.get(name)
        if cases is None:
            cases = [(f"{event} {matcher or '-'}: no crash", None, "exit0", "")]
        for label, payload, expect, want in cases:
            if payload is not None and payload.get("hook_event_name") and payload["hook_event_name"] != event:
                continue
            if payload is None and "UserPromptSubmit" not in event:
                payload = {"hook_event_name": event, "session_id": "smoke", "cwd": str(project)}
            checked += 1
            if VERBOSE:
                print(f"{event:<18} {name:<28} {label}")
            err = check(name, expect, run_hook(command, payload, env), want)
            if err:
                failures.append(f"{event} {name}: {label}: {err}")
    for name in plan:
        if name not in covered:
            failures.append(f"hooks.json has no hook {name}, but there is a scenario for it")
    for line in failures:
        print("FAIL", line)
    print(f"hook scenarios checked: {checked}; mismatches: {len(failures)}")
    shutil.rmtree(root, ignore_errors=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
