#!/usr/bin/env python3
"""action_classes.py - which side effect a shell command has (shared by hands_off.py and in_use_guard.py).

classify(command) -> list of (kind, label). The command is parsed by cmdparse.py (quotes removed, wrappers sh -c,
cmd /c, powershell -Command, eval and ssh <host> "..." expanded), so words inside a quoted message or an echo are not
commands. Kinds:

  git_write   git commit / push / merge / tag / cherry-pick / rebase / revert / am (a read-only form is not flagged)
  vm_up       a virtual machine is switched on or resumed
  vm_down     a virtual machine or a host is shut down, rebooted, suspended
  svc_up      a service, container or database is started
  svc_down    a service, container or database is stopped or restarted
  tracker     a change in an issue tracker or a code host (create, edit, close, merge, comment ...)
  revoke      access is taken away (a user, a key, a group member, a token, a firewall block)

Only the command text is read: nothing is executed, no network. A read form (status, list, view, is-active) gives no
hit. `-WhatIf` and `--dry-run` forms give no hit. Any error - an empty list (the callers are fail-open).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cmdparse  # noqa: E402

GIT_WRITE = "git_write"
VM_UP = "vm_up"
VM_DOWN = "vm_down"
SVC_UP = "svc_up"
SVC_DOWN = "svc_down"
TRACKER = "tracker"
REVOKE = "revoke"

PS_CMDLETS = {
    "stop-service": SVC_DOWN, "restart-service": SVC_DOWN, "suspend-service": SVC_DOWN,
    "start-service": SVC_UP, "resume-service": SVC_UP,
    "stop-vm": VM_DOWN, "restart-vm": VM_DOWN, "suspend-vm": VM_DOWN, "save-vm": VM_DOWN,
    "shutdown-vmguest": VM_DOWN, "restart-vmguest": VM_DOWN, "suspend-vmguest": VM_DOWN, "stop-vmguest": VM_DOWN,
    "stop-computer": VM_DOWN, "restart-computer": VM_DOWN,
    "start-vm": VM_UP, "resume-vm": VM_UP, "start-vmguest": VM_UP,
    "remove-localuser": REVOKE, "disable-localuser": REVOKE, "remove-aduser": REVOKE, "disable-adaccount": REVOKE,
    "remove-adgroupmember": REVOKE, "remove-localgroupmember": REVOKE, "remove-netfirewallrule": REVOKE,
    "remove-vipermission": REVOKE, "remove-virole": REVOKE, "remove-sshkey": REVOKE,
}
PS_WRAPPERS = {"foreach-object", "%", "foreach", "invoke-command", "icm", "start-job", "where-object", "?",
               "start-threadjob", "invoke-parallel"}
HTTP_CLIENTS = {"curl", "wget", "http", "https", "xh", "invoke-restmethod", "irm", "invoke-webrequest", "iwr"}
MUTATING_METHODS = {"post", "put", "patch", "delete"}
TRACKER_URL = re.compile(
    r"api\.clickup\.com|atlassian\.net|/rest/api/|api\.linear\.app|api\.github\.com|/api/v1/(repos|issues|orgs|teams|"
    r"admin|user)|/api/v4/|/api/v3/|api\.trello\.com|app\.asana\.com|youtrack|redmine|api\.notion\.com|"
    r"/(issues|pulls|merge_requests|boards|tasks?|projects|milestones|labels|comments)(/|\?|$)", re.I)
REVOKE_URL = re.compile(r"/(keys?|deploy_keys|collaborators|members|memberships|invitations|tokens?|access|permissions|"
                        r"authorized\w*|users/[^/\s]+)(/|\?|$)", re.I)
VM_POWER_URL = re.compile(r"/power(\?[^\s]*action=|/)(stop|reset|suspend|shutdown|reboot|start|on|off)\b|"
                          r"/(poweroff|powerOff|shutdown|reboot|suspend)(Guest)?\b", re.I)
TRACKER_ACTIONS = {"create", "edit", "close", "reopen", "merge", "comment", "delete", "review", "ready", "lock",
                   "unlock", "transfer", "pin", "unpin", "develop", "set", "remove", "add", "rename", "archive",
                   "unarchive", "fork", "upload", "link", "update", "note", "assign", "move", "label", "approve"}
TRACKER_NOUNS = {"issue", "issues", "pr", "pulls", "pull", "pulls", "mr", "release", "releases", "project", "label",
                 "labels", "milestone", "milestones", "gist", "repo", "repos", "secret", "variable", "ruleset",
                 "ssh-key", "gpg-key", "deploy-key", "comment", "comments", "branches", "branch", "notification"}
IMPLIES_POST = {"-f", "-F", "--field", "--raw-field", "--input"}


def _texts(words) -> list[str]:
    return [w[0] for w in words if not w[2]]


def _git_sub(args: list[str]) -> tuple[str, list[str]]:
    i = 0
    while i < len(args):
        t = args[i]
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"):
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t.lower(), args[i + 1:]
    return "", []


def _git(args: list[str]) -> list[tuple[str, str]]:
    sub, rest = _git_sub(args)
    low = [a.lower() for a in rest]
    if sub in ("commit", "merge", "cherry-pick", "rebase", "revert", "am", "push"):
        if sub == "push" and any(a in ("--dry-run", "-n") for a in low):
            return []
        if sub in ("merge", "rebase", "cherry-pick", "revert", "am") and "--abort" in low:
            return []
        return [(GIT_WRITE, f"git {sub}")]
    if sub == "tag":
        listing = {"-l", "--list", "-n", "--contains", "--points-at", "--merged", "--no-merged", "-v", "--verify",
                   "--sort", "--format"}
        if any(a in listing for a in low):
            return []
        if any(not a.startswith("-") for a in rest):
            return [(GIT_WRITE, "git tag")]
    return []


def _systemctl(args: list[str]) -> list[tuple[str, str]]:
    i, sub = 0, ""
    while i < len(args):
        t = args[i]
        if t in ("-H", "-M", "-t", "-p", "-n", "-o", "-s", "--host", "--machine"):
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        sub = t.lower()
        break
    flags = [a.lower() for a in args]
    if sub in ("poweroff", "reboot", "halt", "suspend", "hibernate", "hybrid-sleep", "kexec", "soft-reboot"):
        return [(VM_DOWN, f"systemctl {sub}")]
    if sub in ("stop", "restart", "try-restart", "reload-or-restart", "try-reload-or-restart", "kill", "mask",
               "isolate") or (sub == "disable" and "--now" in flags):
        return [(SVC_DOWN, f"systemctl {sub}")]
    if sub == "start" or (sub == "enable" and "--now" in flags):
        return [(SVC_UP, f"systemctl {sub}")]
    return []


def _by_verb(label: str, args: list[str], down: set, up: set, pos: int = 0) -> list[tuple[str, str]]:
    """The verb is the word at `pos` of the arguments (service name first for `service <name> <verb>`)."""
    words = [a.lower() for a in args if not a.startswith("-")]
    if len(words) <= pos:
        return []
    verb = words[pos]
    if verb in down:
        return [(SVC_DOWN, f"{label} {verb}")]
    if verb in up:
        return [(SVC_UP, f"{label} {verb}")]
    return []


def _docker(name: str, args: list[str]) -> list[tuple[str, str]]:
    words = [a.lower() for a in args if not a.startswith("-")]
    if not words:
        return []
    if words[0] in ("compose", "stack") and len(words) > 1:
        words = words[1:]
    verb = words[0]
    if verb in ("stop", "restart", "kill", "pause", "down", "rm") and not (verb == "rm" and not any(
            a in ("-f", "--force") for a in args)):
        return [(SVC_DOWN, f"{name} {verb}")]
    if verb in ("start", "unpause", "up"):
        return [(SVC_UP, f"{name} {verb}")]
    return []


def _kubectl(args: list[str]) -> list[tuple[str, str]]:
    words = [a.lower() for a in args if not a.startswith("-")]
    low = [a.lower() for a in args]
    if len(words) >= 2 and words[0] == "rollout" and words[1] == "restart":
        return [(SVC_DOWN, "kubectl rollout restart")]
    if words and words[0] == "scale" and any(a == "--replicas=0" for a in low):
        return [(SVC_DOWN, "kubectl scale 0")]
    if words and words[0] == "delete" and len(words) > 1:
        if words[1] in ("pod", "pods", "deployment", "deployments", "statefulset", "sts", "service", "svc"):
            return [(SVC_DOWN, f"kubectl delete {words[1]}")]
        if words[1] in ("rolebinding", "clusterrolebinding", "serviceaccount", "sa", "secret", "secrets"):
            return [(REVOKE, f"kubectl delete {words[1]}")]
    return []


def _http(name: str, args: list[str]) -> list[tuple[str, str]]:
    low = [a.lower() for a in args]
    method = ""
    for i, a in enumerate(args):  # case matters: curl -x is a proxy, -X is the method
        if (a in ("-X", "--request") or a.lower() == "-method") and i + 1 < len(args):
            method = args[i + 1].lower()
        elif a.startswith("--request=") or a.startswith("--method="):
            method = a.split("=", 1)[1].lower()
        elif a.startswith("-X") and len(a) > 2 and a[2:].isalpha():
            method = a[2:].lower()
    if not method:
        # case matters: curl -f (fail on error) is not a form, -F is; the PowerShell parameters are case-free
        data = any(a in ("-d", "-F", "-T", "--json", "--form", "--upload-file") or a.startswith("--data")
                   or a.startswith("--post") for a in args) or any(a in ("-body", "-infile") for a in low)
        method = "post" if data else "get"
    if "-G" in args and method == "post" and not any(a in ("-X", "--request") for a in args):
        method = "get"
    url = " ".join(a for a in args if "://" in a or a.startswith("/"))
    out: list[tuple[str, str]] = []
    if VM_POWER_URL.search(url) and method in ("post", "put", "patch"):
        out.append((VM_DOWN, f"{name} vm power"))
    if method in MUTATING_METHODS:
        if method == "delete" and REVOKE_URL.search(url):
            out.append((REVOKE, f"{name} DELETE access"))
        if TRACKER_URL.search(url):
            out.append((TRACKER, f"{name} {method.upper()} tracker"))
    return out


def _gh(name: str, args: list[str]) -> list[tuple[str, str]]:
    words = [a for a in args if not a.startswith("-")]
    low = [a.lower() for a in args]
    if not words:
        return []
    sub = words[0].lower()
    if sub == "api":
        method = ""
        for i, a in enumerate(low):
            if a in ("-x", "--method") and i + 1 < len(low):
                method = low[i + 1]
        if not method and any(a in IMPLIES_POST or a.startswith("--field=") or a.startswith("--raw-field=")
                              for a in args):
            method = "post"
        if method in MUTATING_METHODS:
            url = " ".join(words[1:])
            out = [(TRACKER, f"{name} api {method.upper()}")]
            if method == "delete" and REVOKE_URL.search(url):
                out.append((REVOKE, f"{name} api DELETE access"))
            return out
        return []
    act = words[1].lower() if len(words) > 1 else ""
    if sub in ("ssh-key", "gpg-key", "deploy-key") and act == "delete":
        return [(REVOKE, f"{name} {sub} delete"), (TRACKER, f"{name} {sub} delete")]
    if sub in TRACKER_NOUNS and act in TRACKER_ACTIONS:
        return [(TRACKER, f"{name} {sub} {act}")]
    if name in ("tea", "glab") and act in TRACKER_ACTIONS:
        return [(TRACKER, f"{name} {sub} {act}")]
    return []


def _access(name: str, args: list[str]) -> list[tuple[str, str]]:
    low = [a.lower() for a in args]
    words = [a for a in low if not a.startswith("-")]
    if name in ("userdel", "deluser", "delgroup", "gpasswd"):
        if name == "gpasswd" and "-d" not in low:
            return []
        return [(REVOKE, name)]
    if name == "usermod" and any(a in ("-l", "--lock", "-e", "--expiredate") or a.startswith("--expiredate")
                                 for a in low):
        return [(REVOKE, "usermod lock")]
    if name == "passwd" and any(a in ("-l", "-d", "--lock", "--delete") for a in low):
        return [(REVOKE, "passwd lock")]
    if name == "chage" and "-e" in low:
        return [(REVOKE, "chage expire")]
    if name == "ufw" and words and words[0] in ("deny", "reject", "delete", "limit"):
        return [(REVOKE, f"ufw {words[0]}")]
    if name in ("iptables", "ip6tables", "nft", "ip6tables-legacy", "iptables-legacy"):
        if any(a in ("drop", "reject") for a in low) and any(a in ("-a", "-i", "-r", "add", "insert") for a in low):
            return [(REVOKE, f"{name} block")]
        return []
    if name == "firewall-cmd" and any(a.startswith("--remove") or "reject" in a for a in low):
        return [(REVOKE, "firewall-cmd remove")]
    if name == "netsh" and "advfirewall" in low:
        if ("add" in low and "action=block" in low) or ("delete" in low and "rule" in low):
            return [(REVOKE, "netsh firewall block")]
        return []
    if name == "net" or name == "net1":
        if words and words[0] == "user" and any(a == "/delete" or a == "/active:no" for a in low):
            return [(REVOKE, "net user")]
        if words and words[0] == "localgroup" and "/delete" in low:
            return [(REVOKE, "net localgroup")]
    if name in ("forgejo", "gitea") and "admin" in words and "user" in words and "delete" in words:
        return [(REVOKE, f"{name} admin user delete")]
    if name == "vault" and len(words) >= 2 and words[0] in ("token", "lease") and words[1] == "revoke":
        return [(REVOKE, "vault revoke")]
    if name == "certbot" and "revoke" in words:
        return [(REVOKE, "certbot revoke")]
    if name == "aws" and any(w in ("delete-user", "delete-access-key", "detach-user-policy",
                                   "remove-user-from-group", "delete-login-profile") for w in words):
        return [(REVOKE, "aws iam revoke")]
    if name == "az" and "role" in words and "assignment" in words and "delete" in words:
        return [(REVOKE, "az role assignment delete")]
    if name == "gcloud" and any("remove-iam-policy-binding" in w for w in words):
        return [(REVOKE, "gcloud remove-iam-policy-binding")]
    return []


def _host_power(name: str, args: list[str]) -> list[tuple[str, str]]:
    low = [a.lower() for a in args]
    if name == "shutdown":
        if any(a in ("-c", "/a", "--help") for a in low):
            return []
        return [(VM_DOWN, "shutdown")]
    if name in ("reboot", "poweroff", "halt"):
        return [(VM_DOWN, name)]
    if name in ("init", "telinit") and low[:1] in (["0"], ["6"]):
        return [(VM_DOWN, f"{name} {low[0]}")]
    return []


def _vm_tools(name: str, args: list[str]) -> list[tuple[str, str]]:
    low = [a.lower() for a in args]
    words = [a for a in low if not a.startswith("-")]
    if name == "govc":
        if words[:1] == ["vm.power"]:
            if any(a in ("-off", "-s", "-r", "-reset", "-suspend", "-force") for a in low):
                return [(VM_DOWN, "govc vm.power")]
            if "-on" in low:
                return [(VM_UP, "govc vm.power -on")]
        if words[:1] in (["vm.destroy"], ["vm.shutdown"]):
            return [(VM_DOWN, f"govc {words[0]}")]
        return []
    if name == "virsh":
        verb = words[0] if words else ""
        if verb in ("shutdown", "destroy", "reboot", "reset", "suspend", "managedsave", "undefine", "save"):
            return [(VM_DOWN, f"virsh {verb}")]
        if verb in ("start", "create", "resume"):
            return [(VM_UP, f"virsh {verb}")]
        return []
    if name == "vboxmanage":
        if words[:1] == ["startvm"]:
            return [(VM_UP, "VBoxManage startvm")]
        if words[:1] == ["controlvm"] and len(words) > 2 and words[2] in (
                "poweroff", "acpipowerbutton", "reset", "savestate", "pause", "shutdown"):
            return [(VM_DOWN, f"VBoxManage controlvm {words[2]}")]
        return []
    if name in ("qm", "pct"):
        verb = words[0] if words else ""
        if verb in ("stop", "shutdown", "reboot", "reset", "suspend", "destroy"):
            return [(VM_DOWN, f"{name} {verb}")]
        if verb in ("start", "resume"):
            return [(VM_UP, f"{name} {verb}")]
        return []
    if name == "vmrun":
        verb = words[0] if words else ""
        if verb in ("stop", "reset", "suspend"):
            return [(VM_DOWN, f"vmrun {verb}")]
        if verb == "start":
            return [(VM_UP, "vmrun start")]
        return []
    if name == "vagrant":
        verb = words[0] if words else ""
        if verb in ("halt", "suspend", "destroy", "reload"):
            return [(VM_DOWN, f"vagrant {verb}")]
        if verb in ("up", "resume"):
            return [(VM_UP, f"vagrant {verb}")]
    return []


def _stage_hits(name: str, words: list, raw: list, dyn_head: bool) -> list[tuple[str, str]]:
    args = _texts(words)
    low = [a.lower() for a in args]
    if any(a in ("-whatif", "--dry-run", "-confirm:$false -whatif") for a in low):
        return []
    if dyn_head:
        return []
    if name == "git":
        return _git(args)
    if name == "systemctl":
        return _systemctl(args)
    if name in ("service", "rc-service"):
        if name == "rc-service":
            return _by_verb(name, args, {"stop", "restart"}, {"start"}, 1)
        return _by_verb(name, args, {"stop", "restart", "force-reload"}, {"start"}, 1)
    if name in ("supervisorctl", "pm2", "sv", "nssm"):
        return _by_verb(name, args, {"stop", "restart", "delete", "down", "kill"}, {"start", "up"}, 0)
    if name in ("net", "net1"):
        words_l = [a for a in low if not a.startswith("/")]
        if words_l[:1] == ["stop"]:
            return [(SVC_DOWN, "net stop")]
        if words_l[:1] == ["start"]:
            return [(SVC_UP, "net start")]
        return _access(name, args)
    if name in ("sc", "sc.exe"):
        verb = [a for a in low if not a.startswith("\\\\")][:1]
        if verb and verb[0] in ("stop", "pause"):
            return [(SVC_DOWN, "sc stop")]
        if verb and verb[0] in ("start", "continue"):
            return [(SVC_UP, "sc start")]
        return []
    if name in ("docker", "docker-compose", "podman", "podman-compose", "nerdctl"):
        return _docker(name, args)
    if name == "kubectl":
        return _kubectl(args)
    if name in ("pg_ctl", "pg_ctlcluster", "mysqladmin", "rabbitmqctl", "redis-cli", "mongod", "pg_ctl.exe"):
        hit = _by_verb(name, args, {"stop", "restart", "shutdown", "kill"}, {"start"}, 0)
        if hit:
            return hit
        for a in low:
            if a in ("stop", "restart", "shutdown"):
                return [(SVC_DOWN, f"{name} {a}")]
            if a == "start":
                return [(SVC_UP, f"{name} start")]
        return []
    if name in ("reboot", "poweroff", "halt", "shutdown", "init", "telinit"):
        return _host_power(name, args)
    if name in ("govc", "virsh", "vboxmanage", "qm", "pct", "vmrun", "vagrant"):
        return _vm_tools(name, args)
    if name in HTTP_CLIENTS:
        return _http(name, args)
    if name in ("gh", "tea", "glab"):
        return _gh(name, args)
    out = _access(name, args)
    if out:
        return out
    if name in PS_CMDLETS:
        if name == "set-service":
            return []
        return [(PS_CMDLETS[name], name)]
    if name == "set-service" and "disabled" in low:
        return [(SVC_DOWN, "set-service disabled")]
    if name.startswith("revoke-"):
        return [(REVOKE, name)]
    if name in ("new-netfirewallrule",) and any(a == "block" for a in low):
        return [(REVOKE, name)]
    return []


def classify(command: str) -> list[tuple[str, str]]:
    """All side-effect hits of the command (empty list - none or unknown). Never raises."""
    try:
        return _classify(command)
    except Exception:
        return []


DATA_RECEIVERS = {"cat", "tee", "python", "python3", "py", "node", "perl", "ruby", "php", "git", "gh", "sed", "awk",
                  "tr", "wc", "base64", "jq", "sort", "head", "tail", "grep", "dd", "xxd", "go", "cargo", "rustc",
                  "write-output", "set-content", "add-content", "out-file"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
HERE_STRING = re.compile(r"@(['\"])\s*\n.*?\n\s*\1@", re.S)


def _without_data(command: str) -> str:
    """The command text without the text that is data: PowerShell here-strings and the heredoc bodies fed to a
    command that only reads or stores them (cat, tee, python, git commit -F -). A body fed to ssh, sh, bash or any
    other command is kept: the receiver runs it."""
    command = HERE_STRING.sub("''", command)
    if "<<" not in command:
        return command
    kept: list[str] = []
    pending: list[tuple[str, bool]] = []  # (terminator, drop the body)
    for line in command.split("\n"):
        if pending:
            if line.strip() == pending[0][0]:
                pending.pop(0)
            elif not pending[0][1]:
                kept.append(line)
            continue
        kept.append(line)
        for m in HEREDOC.finditer(line):
            head = line[:m.start()]
            try:
                stages = cmdparse.expand(head)
                names = [cmdparse.head_args(st)[0] for pipe in stages for st in pipe]
            except Exception:
                names = []
            drop = bool(names) and all(n in DATA_RECEIVERS for n in names[-1:])
            pending.append((m.group(2), drop))
    return "\n".join(kept)


WRAPPER_BEFORE = re.compile(r"\b(?:ssh|bash|sh|zsh|dash|ksh|eval|su|pwsh|powershell|cmd|xargs|watch)(?:\.exe)?\b")


def _mask_inert_substitutions(command: str) -> str:
    """Backticks and `$(` inside single quotes run nothing: `echo 'fix `git commit` first' >> notes.md`. The parser
    reads them as substitutions, so inside a single-quoted string that is not an argument of a wrapper (ssh, sh -c,
    eval, pwsh ...) they are turned into harmless characters."""
    if "`" not in command and "$(" not in command:
        return command
    out: list[str] = []
    i, n = 0, len(command)
    dq = False
    while i < n:
        ch = command[i]
        if ch == "\\" and not dq and i + 1 < n:
            out.append(command[i:i + 2])
            i += 2
            continue
        if ch == '"':
            dq = not dq
        if ch == "'" and not dq:
            j = command.find("'", i + 1)
            if j < 0:
                out.append(command[i:])
                break
            body = command[i + 1:j]
            line_start = max(command.rfind("\n", 0, i), command.rfind(";", 0, i), command.rfind("&", 0, i),
                             command.rfind("|", 0, i)) + 1
            if ("`" in body or "$(" in body) and not WRAPPER_BEFORE.search(command[line_start:i]):
                body = body.replace("`", "\u00b4").replace("$(", "$ (")
            out.append("'" + body + "'")
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


VAR_HEAD = re.compile(r"^\$\{?(?:[A-Z][A-Z0-9_]*|\w*[sS][sS][hH]\w*)\}?$")  # `$T 'cmd'`, `$ssh 'cmd'`; not `$_` or `$l.Count`


def _remote_texts(name: str, words: list, dyn: bool) -> list:
    """Commands that the parser does not unwrap: `ssh $OPTS host 'systemctl stop x'` (options in a variable shift the
    host), `$SSH 'systemctl stop x'` (the head is a variable), `wsl -d Ubuntu -- systemctl stop x`. Every quoted word
    with a space of such a stage is parsed as a command line of its own."""
    out: list = []
    if name == "wsl":
        texts = _texts(words)
        if "--" in texts:
            out += cmdparse.expand(" ".join(texts[texts.index("--") + 1:]), 1)
        return out
    if name not in ("ssh", "sshpass", "plink") and not (dyn and VAR_HEAD.match(name)):
        return out
    for text in _texts(words):
        if " " in text.strip() and len(text) > 8 and not text.startswith("-"):
            out += cmdparse.expand(text, 1)
    return out


def _classify(command: str) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    command = _mask_inert_substitutions(_without_data(command or ""))
    pipes = list(cmdparse.expand(command or ""))
    for pipe in list(pipes):
        for stage in pipe:
            name, words, dyn = cmdparse.head_args(stage)
            pipes += _remote_texts(name, words, dyn)
    for pipe in pipes:
        for stage in pipe:
            name, words, dyn = cmdparse.head_args(stage)
            found = _stage_hits(name, words, stage, dyn)
            # PowerShell cmdlets inside a script block or after a wrapper: `% { Stop-VM $_ }`, `& Stop-VM`
            if not found:
                found = _ps_inner(name, stage)
            for h in found:
                if h not in seen:
                    seen.add(h)
                    hits.append(h)
    return hits


def _ps_inner(head: str, stage: list) -> list[tuple[str, str]]:
    texts = [w[0] for w in stage if not w[2]]
    out: list[tuple[str, str]] = []
    prev = ""
    for i, t in enumerate(texts):
        bare = t.lstrip("{(&@").rstrip("});").lower()
        if bare in PS_CMDLETS and (t[:1] in "{(&" or prev.lstrip("{(&").rstrip() in ("", "&", "{", "(")
                                   or head in PS_WRAPPERS or prev in ("-scriptblock",)):
            rest = [x.lower() for x in texts[i + 1:]]
            if "-whatif" not in rest:
                out.append((PS_CMDLETS[bare], bare))
        prev = t.lower()
    return out
