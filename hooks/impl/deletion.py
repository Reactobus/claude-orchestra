"""Deletions allowed by the plugin's command guard.

1) recursive_allowed(cmd, lines) - recursive deletion (rm -rf, Remove-Item -Recurse, rd /s):
   - lines of delete-allow.txt: a path (exactly this folder), a path ending with "/" (a root: strictly inside), a mask
     with "*" in one folder name (`my-project*/output/`); a line `remote: <user@host> <port> <prefix>` allows exactly
     `ssh -p <port> <user@host> 'rm -rf <prefix><digits>[-suffix]...'` and nothing else;
   - paths are absolute, without `..`; the command has no variables and no masks except the deletion words and flags.
2) own_test_allowed(cmd, path, registry_lines, forbidden) - a plain deletion of the agent's own model test file:
   an exact path from the registry; folders, masks, `..`, moving, copying, writing, -Recurse - no; forbidden
   roots (key hooks.own_test_forbidden) are not accepted by the registry. "Model file" means an extension from
   hooks.model_extensions (passed as `extensions`; the plugin default is empty, so nothing counts as a model file).

The command is passed as a string; the functions return bool. Nothing is raised outward (any failure - False, that is, a block).
"""
from __future__ import annotations

import re

ALLOWED_WORDS = {
    "rm", "-rf", "-fr", "-r", "-f", "remove-item", "-recurse", "-force", "-literalpath", "-path",
    "-erroraction", "silentlycontinue", "continue", "rmdir", "rd", "/s", "/q", "cmd", "/c", "&&", ";",
}
# Absolute paths: `C:\x`, `C:/x`, Git Bash `/c/x` and POSIX `/home/u/x` (two or more segments, so the cmd flags
# `/s`, `/q`, `/c` are not taken for paths). Unquoted: not in the middle of a word or after `.`, `~`, `-`, `$`.
PATH_RE = re.compile(
    r'"([A-Za-z]:[\\/][^"]*|/[A-Za-z]/[^"]*|/[^"/\s][^"/]*/[^"]*)"'
    r"|'([A-Za-z]:[\\/][^']*|/[A-Za-z]/[^']*|/[^'/\s][^'/]*/[^']*)'"
    r'|(?<![\w"\'/.~$-])([A-Za-z]:[\\/][^\s"\';|&,]*|/[A-Za-z]/[^\s"\';|&,]*|/[^\s"\';|&,/]+/[^\s"\';|&,]*)'
)
GITBASH_RE = re.compile(r"^/([a-z])/")
SUFFIX = r"(?:-[A-Za-z0-9_-]+)?"
MUTATING = re.compile(
    r"(^|[\s;&|(])(mv|move|ren|rename|move-item|mi|rename-item|rni|copy-item|cp|set-content|out-file|clear-content)"
    r"(\s|$)|>",
    re.I,
)
RECURSIVE = re.compile(r"(^|\s)-(r|rf|fr|recurse)(\s|$)", re.I)


REMOTE_TOK = r"[A-Za-z0-9_.\-/:\\]+"  # a path without spaces, quotes, variables or masks
REMOTE_SHAPES = [
    rf"rm -(?:rf|fr) (?P<p>{REMOTE_TOK})",                                   # Linux
    # Windows cmd: the path may be quoted; the closing quote must match the opening one (backreference q)
    rf"rmdir /s /q (?P<q>[\"]?)(?P<p>{REMOTE_TOK})(?P=q)",
    rf"Remove-Item -Recurse -Force (?P<p>{REMOTE_TOK})",                     # Windows PowerShell
    rf"powershell(?:\.exe)? (?:-NoProfile )?-Command (?:['\"])?Remove-Item -Recurse -Force (?P<p>{REMOTE_TOK})['\"]?",
    # 0.10.46: PowerShell with -LiteralPath, path quoted or not, one command, no chain
    rf"powershell(?:\.exe)? (?:-NoProfile )?-Command Remove-Item -LiteralPath (?P<q>[\"]?)(?P<p>{REMOTE_TOK})(?P=q) -Recurse -Force",
]


def _remote_legacy(cmd: str, host: str, port: str, prefix: str) -> bool:
    """Legacy form (without a list of ssh users): `remote: user@host port prefix`, command `rm -rf <prefix><digits>[-suffix]...`."""
    target = re.escape(prefix) + r"\d+" + SUFFIX
    pattern = (rf"ssh -p {re.escape(port)} {re.escape(host)} (['\"])rm -(?:rf|fr) "
               rf"{target}(?: {target})*\1")
    return re.fullmatch(pattern, cmd.strip()) is not None


def _remote_new(cmd: str, target: str, prefix: str) -> bool:
    """A line `remote: <user[,user2]>@<host>[:port] <prefix>`: exactly one deletion command inside ssh.
    The path starts with the prefix (a `*` mask in the last name works as it does locally); no `..`, variables or chains."""
    if "@" not in target:
        return False
    users_s, hostport = target.rsplit("@", 1)
    host, _, port = hostport.partition(":")
    users = [u for u in users_s.split(",") if u]
    if not users or not host:
        return False
    m = re.fullmatch(r"ssh (?:-p (\d+) )?(\S+)@(\S+) (['\"]?)(.+)\4", cmd.strip())
    if not m:
        return False
    cport, cuser, chost, _, inner = m.groups()
    if cuser not in users or chost != host or (cport or "") != port:
        return False
    for shape in REMOTE_SHAPES:
        sm = re.fullmatch(shape, inner.strip(), re.I)
        if sm:
            break
    else:
        return False
    p = sm.group("p").replace("\\", "/").lower()
    if ".." in p.split("/"):
        return False
    pre = prefix.strip().replace("\\", "/").lower()
    pat = re.escape(pre).replace(r"\*", "[^/]*")
    full = pat + ".+" if pre.endswith("/") else pat + "(?:/.+)?"
    return re.fullmatch(full, p.rstrip("/")) is not None


def _remote_allowed(cmd: str, lines: list[str]) -> bool:
    for line in lines:
        parts = line.split("#", 1)[0].split()
        if not parts or parts[0] != "remote:":
            continue
        if len(parts) == 4 and _remote_legacy(cmd, parts[1], parts[2], parts[3]):
            return True
        if len(parts) == 3 and _remote_new(cmd, parts[1], parts[2]):
            return True
    return False


def _fold(text: str) -> str:
    """Case of the paths: folded on Windows only (on POSIX /home/me/Allowed and /home/me/allowed are two folders)."""
    import os
    return text.lower() if os.name == "nt" else text


def _root_pattern(line: str):
    """A delete-allow line -> a regular expression for a normalized path ("/", case as the system has it)."""
    root = _fold(line.replace("\\", "/"))
    tail = r".+" if root.endswith("/") else ""  # ending with "/" - strictly inside
    return re.compile(re.escape(root).replace(r"\*", "[^/]*") + tail)


def recursive_allowed(cmd: str, lines: list[str]) -> bool:
    try:
        if re.search(r"[$%`*?]", cmd):
            return False
        if _remote_allowed(cmd, lines):
            return True
        roots = []
        for line in lines:
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("remote:"):
                roots.append(_root_pattern(line))
        found = [next(p for p in m.groups() if p) for m in PATH_RE.finditer(cmd)]
        if not roots or not found:
            return False
        for path in found:
            # bash reads `.\.` as `..`: a dot next to a backslash is refused (plain Windows paths
            # such as C:\proj\x have no dots next to the backslash and stay allowed)
            if re.search(r"\\\.|\.\\", path):
                return False
            norm = GITBASH_RE.sub(lambda m: m.group(1) + ":/", _fold(path.replace("\\", "/"))).rstrip("/")
            if ".." in norm.split("/") or "." in norm.split("/"):
                return False
            if not any(root.fullmatch(norm) for root in roots):
                return False
        rest = PATH_RE.sub(" ", cmd).lower()
        return all(not token or token in ALLOWED_WORDS for token in re.split(r"[\s,]+", rest))
    except Exception:
        return False


# 0.10.74 (task 1023): a refused recursive deletion whose paths are in the approved roots gets ready commands. The
# ssh options `-i <key>` and `-p <port>` and a trailing comment are not paths; the guard checks each suggestion by
# recursive_allowed and the full check before showing it (this function only proposes, it never allows).
HINT_COMMENT = re.compile(r"\s#.*$")
HINT_OPTION = re.compile(r"(?<=\s)-[ip]\s+\S+")
HINT_SSH_TARGET = re.compile(r"\bssh\b(?:\s+-[pi]\s+\S+)*?\s+(?P<t>[A-Za-z0-9_.\\,\-]+@[A-Za-z0-9_.\-]+)")
HINT_SSH_PORT = re.compile(r"\bssh\b.*?\s-p\s+(\d+)")
LINUX_DELETE = re.compile(r"\brm\s+-(?:rf|fr)\b")


HINT_SEP = re.compile(r"&&|\|\||[&;|\n]")
HINT_DELETE = re.compile(r"(?<![\w/-])(?:rmdir|rd)\s+/s\b|(?<![\w/-])rm\s+-\w*r\w*\b|\bRemove-Item\b.*-Recurse\b", re.I)
HINT_ASSIGN = re.compile(r"^\s*(\w+)=(.*)$")
HINT_CD = re.compile(r"^\s*cd\s+(?:/d\s+)?\S+\s*$", re.I)
HINT_VAR = re.compile(r"\$(\w+)|%(\w+)%")


def _hint_norm(p: str) -> str:
    return p.strip().strip("\"'").replace("\\", "/").lower().rstrip("/")


def _hint_paths(text: str) -> list[str]:
    out: list[str] = []
    for m in PATH_RE.finditer(text):
        p = next(g for g in m.groups() if g)
        if p not in out:
            out.append(p)
    return out


def hint_paths(body: str) -> list[str]:
    """0.10.74 fix (task 1023): only the arguments of the deletion commands. A path of another command in the same text
    (dir, if exist, type, copy) is allowed only when it is the same path a deletion removes; a variable is taken only
    when a deletion uses it. Any other path - [] (no suggestion). `cd <path>` is the working folder, not a target."""
    dels: list[str] = []
    assigns: dict[str, list[str]] = {}
    others: list[tuple[str, str]] = []  # (segment, path) of commands that are not deletions
    used: set[str] = set()
    segs = HINT_SEP.split(body)
    for seg in segs:
        if not seg.strip():
            continue
        dm = HINT_DELETE.search(seg)
        if dm:
            # only the text from the deletion on is its argument; what comes before it (if exist X, for, xargs) is
            # another command of the same segment and counts as `others`
            head, tail = seg[:dm.start()], seg[dm.start():]
            dels += _hint_paths(tail)
            used |= {a or b for a, b in HINT_VAR.findall(tail)}
            for p in _hint_paths(head):
                others.append((head, p))
            continue
        am = HINT_ASSIGN.match(seg)
        if am:
            assigns[am.group(1)] = _hint_paths(am.group(2))
            continue
        if HINT_CD.match(seg):
            continue
        for p in _hint_paths(seg):
            others.append((seg, p))
    for var in used:
        dels += assigns.pop(var, [])
    targets = {_hint_norm(p) for p in dels}
    if any(assigns.values()):
        return []  # a variable that no deletion uses holds a path - not for the suggestion
    for _, p in others:
        if _hint_norm(p) not in targets:
            return []
    out: list[str] = []
    for p in dels:
        if p not in out:
            out.append(p)
    return out


def hint_candidates(cmd: str) -> list[str]:
    """One ready command per path removed by `cmd` (a remote one through ssh when the command has ssh, else local).
    An empty list - no deletion path, or a path that is not removed. Not checked here: the guard checks every line."""
    try:
        body = HINT_COMMENT.sub("", cmd)
        paths = hint_paths(HINT_OPTION.sub(" ", body))
        if not paths:
            return []
        t = HINT_SSH_TARGET.search(body)
        target = t.group("t") if t else None
        pm = HINT_SSH_PORT.search(body)
        port = pm.group(1) if pm else None
        linux = LINUX_DELETE.search(body) is not None
        out = []
        for p in paths:
            if target:
                inner = f"rm -rf {p}" if linux else f"rmdir /s /q {p}"
                out.append(f"ssh{' -p ' + port if port else ''} {target} '{inner}'")
            elif re.match(r"^[A-Za-z]:", p) and not linux:
                out.append(f"rmdir /s /q {p}")
            else:
                out.append(f"rm -rf {p}")
        return out
    except Exception:
        return []


def agent_test_allowed(cmd: str, templates: list[str]) -> bool:
    """0.10.52: a recursive delete of exactly one agent test folder: a template `hooks.agent_test_dirs` with `<N>` for
    one folder name (`C:/work/agent-tests/<N>` -> the mask `C:/work/agent-tests/*`). The folder itself is allowed, its root
    is not (no trailing `/`), nor a path two levels down, `..`, a variable or a mask in the command."""
    try:
        lines = [str(t).strip().replace("<N>", "*") for t in templates if str(t).strip() and "<N>" in str(t)]
        if not lines:
            return False
        return recursive_allowed(cmd, lines)
    except Exception:
        return False


def _model_ext_re(extensions) -> "re.Pattern[str] | None":
    """Regular expression of the protected extensions (key hooks.model_extensions); None - the list is empty."""
    exts = [e.strip().lstrip(".") for e in (extensions or []) if e and e.strip().lstrip(".")]
    if not exts:
        return None
    return re.compile(r"\.(" + "|".join(re.escape(e) for e in exts) + r")$", re.I)


def _norm_model_path(path: str, extensions=()) -> str | None:
    """Path in the form `c:/dir/file`; None - not absolute, has variables, a mask or `..`, or is not a model file
    (an extension from `extensions`; an empty list - nothing counts as a model file)."""
    norm = path.strip().strip("\"'").replace("\\", "/")
    norm = GITBASH_RE.sub(lambda m: m.group(1) + ":/", norm).lower()
    if re.search(r"[$%`*?<>|]", norm) or ".." in norm.split("/") or not re.match(r"^(?:[a-z]:)?/", norm):
        return None
    ext_re = _model_ext_re(extensions)
    return norm if ext_re and ext_re.search(norm) and not norm.endswith("/") else None


def _under(norm: str, root: str) -> bool:
    return norm == root or norm.startswith(root + "/")


def registry_paths(registry_lines: list[str], forbidden: list[str], extensions=(), agent_lines: list[str] = (),
                   zones: list[str] = ()) -> set[str]:
    """Registry of own test files. A line of `registry_lines` (own-test-files.txt) is the exact path of one file; a
    forbidden root drops it. A line of `agent_lines` (agent-created.jsonl, 0.10.48) is dropped by a forbidden root only
    when it is not strictly inside one of `zones` (hooks.own_test_zones): the owner's narrow zone outranks the wide ban."""
    banned = [f.replace("\\", "/").lower().rstrip("/") for f in forbidden if f.strip()]
    zone_roots = [z.replace("\\", "/").lower().rstrip("/") for z in zones if z.strip()]
    out = set()
    for line in registry_lines:
        norm = _norm_model_path(line.split("#", 1)[0], extensions)
        if not norm:
            continue
        if any(_under(norm, b) for b in banned):
            continue
        out.add(norm)
    for line in agent_lines:
        norm = _norm_model_path(line.split("#", 1)[0], extensions)
        if not norm:
            continue
        in_zone = any(norm.startswith(z + "/") for z in zone_roots)
        if not in_zone and any(_under(norm, b) for b in banned):
            continue
        out.add(norm)
    return out


def own_test_allowed(cmd: str, path: str, registry_lines: list[str], forbidden: list[str], extensions=(),
                     agent_lines: list[str] = (), zones: list[str] = ()) -> bool:
    try:
        if MUTATING.search(cmd) or RECURSIVE.search(cmd):
            return False
        norm = _norm_model_path(path, extensions)
        return norm is not None and norm in registry_paths(registry_lines, forbidden, extensions, agent_lines, zones)
    except Exception:
        return False
