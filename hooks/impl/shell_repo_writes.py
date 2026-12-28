#!/usr/bin/env python
"""Ban on writing tracked git files from shell (called from guard.py; key guard.shell_repo_writes, off by default).

Blocked are the write forms that agents use to edit files through Bash/PowerShell instead of the Edit/Write tool:
  - redirection `>`, `>>`, `>|` into a file path (including `cat <<EOF > file`);
  - `tee [-a] <path>`;
  - `sed -i` / `perl -i` (all words of the segment with paths);
  - `python -c` / `python -` (heredoc body): a literal path in open(..., 'w'|'a'|'x') and Path(...).write_*;
  - PowerShell Set-Content / Add-Content / Out-File: the path after the command or after -Path/-FilePath/-LiteralPath;
  - code run by an interpreter held in a variable (`"$python_bin" - <<'EOF'`) with a write whose path is a variable or
    an argument (0.10.68): a tracked file whose name is a string literal of that code is blocked.

A target is blocked only if it is a TRACKED git file (`git ls-files --error-unmatch`) inside any git repository.
Not blocked: reading (cat, grep, git diff), redirection to /dev/null and NUL, `2>&1`, writes to files outside git,
untracked (new) files, paths from guard.shell_repo_writes_exempt (by default the project's `output` and the temp folder).

Known gap: `cp` and `mv` (and their PowerShell equivalents Copy-Item / Move-Item) are not checked - overwriting a
tracked file with a copy from another place is not caught by this rule. Edit through Edit/Write.

Input - the project path and the command text; output - the refusal text (str) or None. Any parse error - None (fail-open).
"""
from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import tempfile
from pathlib import Path

HOW_TO = ("edit the file with the Edit/Write tool; for files outside git and for the exceptions "
          "(guard.shell_repo_writes_exempt) writing from shell is allowed")
WRITE_CMDS = {"sed", "perl", "tee", "set-content", "add-content", "out-file"}
PS_CMDS = {"set-content", "add-content", "out-file"}
PS_PATH_OPTS = {"-path", "-filepath", "-literalpath"}
PS_VALUE_OPTS = {"-encoding", "-value", "-width", "-append", "-force", "-nonewline"}
PY_OPEN = re.compile(r"""open\(\s*(['"])([^'"\n]+)\1\s*,\s*(['"])[waxWAX]b?\+?\3""")
PY_PATHW = re.compile(r"""Path\(\s*(['"])([^'"\n]+)\1\s*\)\s*\.\s*write_(?:text|bytes)""")
PY_RUN = re.compile(r"(?:^|[\s/\\;&|(])(?:python[\w.]*|py)(?:\.exe)?(?=\s|$)", re.I)
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
DRIVE = re.compile(r"^/([a-zA-Z])(/.*)?$")
NULL_DEVICES = ("/dev/null", "nul")


def split_heredocs(cmd: str) -> tuple[str, str]:
    """Text without heredoc bodies, and the heredoc bodies separately."""
    kept, bodies, pending = [], [], []
    for line in cmd.split("\n"):
        if pending:
            if line.strip() == pending[0]:
                pending.pop(0)
            else:
                bodies.append(line)
            continue
        kept.append(line)
        for m in HEREDOC.finditer(line):
            pending.append(m.group(2))
    return "\n".join(kept), "\n".join(bodies)


def tokenize(text: str) -> list[tuple[str, str]]:
    """Words ('w', text) and operators ('op', operator), respecting quotes."""
    out: list[tuple[str, str]] = []
    i, n = 0, len(text)
    buf: list[str] = []
    have = False
    ops = ("&&", "||", ">>", ">|", ">&", ">", "|", ";", "&", "<")

    def flush() -> None:
        nonlocal buf, have
        if have:
            out.append(("w", "".join(buf)))
        buf, have = [], False

    while i < n:
        c = text[i]
        if c in "\"'":
            j = text.find(c, i + 1)
            if j < 0:
                j = n
            buf.append(text[i + 1:j])
            have = True
            i = j + 1
            continue
        if c.isspace():
            flush()
            i += 1
            continue
        op = next((o for o in ops if text.startswith(o, i)), None)
        if op:
            flush()
            out.append(("op", op))
            i += len(op)
            continue
        buf.append(c)
        have = True
        i += 1
    flush()
    return out


def segments(tokens: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """Command segments: separators | ; && || &."""
    segs: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    for kind, val in tokens:
        if kind == "op" and val in ("|", ";", "&&", "||", "&"):
            segs.append(cur)
            cur = []
        else:
            cur.append((kind, val))
    segs.append(cur)
    return segs


def redirect_targets(tokens: list[tuple[str, str]]) -> list[str]:
    targets = []
    for k, (kind, val) in enumerate(tokens):
        if kind == "op" and val in (">", ">>", ">|"):
            if k + 1 < len(tokens) and tokens[k + 1][0] == "w":
                targets.append(tokens[k + 1][1])
    return targets


def _ps_targets(rest: list[str]) -> list[str]:
    """Paths of a PowerShell write: values of -Path/-FilePath/-LiteralPath, otherwise the first positional word
    (values of known parameters are skipped)."""
    found: list[str] = []
    k = 0
    while k < len(rest):
        w = rest[k]
        lw = w.lower()
        if lw in PS_PATH_OPTS and k + 1 < len(rest):
            found.append(rest[k + 1])
            k += 2
            continue
        if lw in PS_VALUE_OPTS:
            k += 2 if lw in ("-encoding", "-value", "-width") else 1
            continue
        if w.startswith("-"):
            k += 1
            continue
        if not found:
            found.append(w)
            break
        k += 1
    return found


def command_targets(seg: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Pairs (path, how) for one command (segment): tee, sed/perl -i, Set-Content and relatives."""
    targets: list[tuple[str, str]] = []
    words = [v for kind, v in seg if kind == "w"]
    if not words:
        return targets
    head = words[0].lower()
    if head == "tee":
        targets += [(w, "tee") for w in words[1:] if not w.startswith("-")]
    elif head in ("sed", "perl") and any(
        w == "--in-place" or (w.startswith("-") and not w.startswith("--") and "i" in w[1:].split(".")[0])
        for w in words[1:]
    ):
        targets += [(w, f"{head} -i") for w in words[1:] if not w.startswith("-")]
    elif head in PS_CMDS:
        targets += [(w, words[0]) for w in _ps_targets(words[1:])]
    return targets


CD_CMDS = {"cd", "pushd", "set-location", "sl", "chdir"}


def python_targets(raw_cmd: str, bodies: str) -> list[tuple[str, str]]:
    """Literal write paths in python code. The code is checked only if the command runs python:
    the body of `cat > x.py <<EOF` without a run is file data, not a write."""
    if not PY_RUN.search(raw_cmd):
        return []
    text = raw_cmd + "\n" + bodies
    found = [(m.group(2), "python open(..., 'w')") for m in PY_OPEN.finditer(text)]
    found += [(m.group(2), "python Path(...).write_*") for m in PY_PATHW.finditer(text)]
    return found


INTERPRETER = re.compile(
    r"""(?:^|[\s/\\;&|(\"'])(?:\$\{?\w*(?:python|py|node|pwsh|powershell)\w*\}?|python[\w.]*|py|node|nodejs|pwsh|powershell)"""
    r"""(?:\.exe)?(?=\s|$|[\"';)])""", re.I)
# 0.10.68: a write whose path is a variable or a function argument (`open(p, "w")`, `p.write_bytes(...)`): the path is not
# a literal, so the literal strings of the code are checked against the tracked files of the repository.
NONLIT_OPEN = re.compile(r"""open\(\s*(?!['"])[^,()\n]+,\s*(['"])[waxWAX]b?\+?\1""")
NONLIT_WRITE = re.compile(r"""\.write_(?:text|bytes)\(""")
STR_LIT = re.compile(r"""(['"])([^'"\n]{3,300})\1""")
READ_AFTER = re.compile(r"""\s*\)?\s*\.read_(?:text|bytes)\(|\s*,\s*encoding=[^)\n]*\)\s*\.read""")
NODE_WRITE = re.compile(r"""(?:writeFileSync|appendFileSync|writeFile|appendFile)\(\s*(['"])([^'"\n]+)\1""")
PS_WRITE = re.compile(r"""(?:Set-Content|Add-Content|Out-File)\s+(?:-(?:FilePath|Path|LiteralPath)\s+)?(['"]?)([^\s'";|)]+)\1""",
                      re.I)


def interpreter_write_targets(raw_cmd: str, bodies: str) -> list[tuple[str, str]]:
    """Literal write paths in code run by an interpreter (python heredoc or -c, node -e, pwsh -c): open(..., 'w'|'a'|'x'),
    Path(...).write_*, fs.writeFileSync / appendFileSync, Set-Content / Add-Content / Out-File. A command without an
    interpreter gives nothing: the text of a heredoc that cat writes is data, not code."""
    if not INTERPRETER.search(raw_cmd):
        return []
    text = raw_cmd + "\n" + bodies
    found = [(m.group(2), "python open(..., 'w')") for m in PY_OPEN.finditer(text)]
    found += [(m.group(2), "python Path(...).write_*") for m in PY_PATHW.finditer(text)]
    found += [(m.group(2), "node fs.write*") for m in NODE_WRITE.finditer(text)]
    found += [(m.group(2), "PowerShell Set-Content/Out-File") for m in PS_WRITE.finditer(text)]
    return found


def _base_folder(cmd: str, cwd: str) -> str:
    """Folder the command starts in: the first `cd` with a literal path, otherwise the session folder."""
    text, _ = split_heredocs(cmd)
    for seg in segments(tokenize(text)):
        words = [v for kind, v in seg if kind == "w"]
        if words and words[0].lower() in CD_CMDS and len(words) > 1 and words[1] != "-":
            if "$" not in words[1] and "%" not in words[1]:
                moved = resolve(words[1], cwd)
                if moved is not None:
                    return str(moved)
        if words:
            break
    return cwd


def nonliteral_code_write(cmd: str, cwd: str, project_dir: Path, exempt: list[str]) -> tuple[Path, str] | None:
    """0.10.68: code run by an interpreter (python, node, pwsh) writes with a path that is a variable or an
    argument: `open(p, "w")`, `p.write_text(...)`. The path cannot be resolved, so every string literal of the code that
    names a file (`pyproject.toml`, `app.js`) is taken as a candidate: a tracked git file with that name - the write
    is blocked. Over-approximation by design: a script with a non-literal write that also names a tracked file.
    Any error - None (fail-open)."""
    try:
        if not INTERPRETER.search(cmd):
            return None
        _, bodies = split_heredocs(cmd)
        code = cmd + "\n" + bodies
        if not (NONLIT_OPEN.search(code) or NONLIT_WRITE.search(code)):
            return None
        base = Path(_base_folder(cmd, cwd))
        top = repo_root(base / "_probe")
        if top is None:
            return None
        raw = subprocess.run(["git", "-C", str(top), "ls-files"], capture_output=True, timeout=20).stdout
        listing = raw.decode("utf-8", "replace").splitlines()
        rules = exempt_rules(exempt, project_dir)
        for m in STR_LIT.finditer(code):
            lit = m.group(2).strip().replace("\\", "/")
            if "$" in lit or "%" in lit or " " in lit or "." not in lit or ".." in lit.split("/"):
                continue
            if READ_AFTER.match(code, m.end()):  # `Path("x").read_text()`, `open("x", encoding=...).read()`: a read
                continue
            found = []
            direct = resolve(lit, str(base))
            if direct is not None and tracked(direct):
                found.append(direct)
            else:
                found += [top / f for f in listing if f == lit or f.endswith("/" + lit)]
            for path in found:
                if not is_exempt(path, rules):
                    return path, "a path set in code (variable or argument)"
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return None


def find_interpreter_write(cmd: str, cwd: str, project_dir: Path, exempt: list[str]) -> str | None:
    """Reason (ask the owner) if an interpreter in the command writes a TRACKED git file outside the exemptions.
    Relative paths are taken from the session folder (cd inside the command is not followed here: the paths
    that find_write follows are checked there, under guard.shell_repo_writes)."""
    text, bodies = split_heredocs(cmd)
    rules = exempt_rules(exempt, project_dir)
    for word, how in interpreter_write_targets(cmd, bodies):
        path = resolve(word, str(cwd))
        if path is None or is_exempt(path, rules):
            continue
        if tracked(path):
            return (f"an interpreter writes a tracked git file: {path} (method: {how}). Writing through python, "
                    f"node or PowerShell bypasses Edit/Write and the hook checks. {HOW_TO}, or confirm this write.")
    code_hit = nonliteral_code_write(cmd, str(cwd), project_dir, exempt)
    if code_hit is not None:
        return (f"an interpreter writes a tracked git file: {code_hit[0]} (method: {code_hit[1]}). Writing through "
                f"python, node or PowerShell bypasses Edit/Write and the hook checks. {HOW_TO}, or confirm this write.")
    return None


VAR_REF = re.compile(r"\$\{(\w+)\}|\$(\w+)")
ASSIGN_SH = re.compile(r"^(\$?)([A-Za-z_]\w*)=(.*)$", re.S)
GLOB_CHARS = ("*", "?", "[")


def expand(word: str, variables: dict[str, str]) -> str | None:
    """Expansion of simple variables `$VAR`, `${VAR}` set by `VAR=literal` in this same command.
    None - the variable is unknown (or the value contains `$`): the path is unknown and is not checked."""
    if "$" not in word:
        return word
    out: list[str] = []
    pos = 0
    for m in VAR_REF.finditer(word):
        out.append(word[pos:m.start()])
        name = m.group(1) or m.group(2)
        if name not in variables:
            return None
        out.append(variables[name])
        pos = m.end()
    out.append(word[pos:])
    text = "".join(out)
    return None if "$" in text else text


def assignment(words: list[str], variables: dict[str, str]) -> tuple[str, str | None] | None:
    """Variable assignment in a segment: `VAR=literal` or `VAR="literal"` (bash) and `$VAR = "literal"` (PowerShell).
    Returns (name, value or None - if the value is unknown), otherwise None."""
    if len(words) == 1:
        m = ASSIGN_SH.match(words[0])
        if m:
            return m.group(2), _literal(m.group(3), variables)
    if len(words) == 3 and words[0].startswith("$") and words[1] == "=":
        return words[0][1:], _literal(words[2], variables)
    return None


def _literal(value: str, variables: dict[str, str]) -> str | None:
    if "%" in value or "`" in value:
        return None
    return expand(value, variables)


def resolve(word: str, cwd: str | None) -> Path | None:
    """Target path. A relative path with an unknown folder (cwd None) is not resolved."""
    p = word.strip()
    if not p or p.startswith("&") or p.startswith("$") or p.lower() in NULL_DEVICES:
        return None
    m = DRIVE.match(p)
    if m:
        p = f"{m.group(1).upper()}:{m.group(2) or '/'}"
    path = Path(p)
    if not path.is_absolute() and not p.startswith("/"):
        if cwd is None:
            return None
        path = Path(cwd) / path
    return path


def repo_root(path: Path) -> Path | None:
    for cand in [path.parent, *path.parent.parents]:
        if (cand / ".git").exists():
            return cand
    return None


def tracked(path: Path) -> bool:
    """True if git tracks the file (ls-files --error-unmatch by name from the file's folder)."""
    root = repo_root(path)
    if root is None:
        return False
    try:
        done = subprocess.run(["git", "-C", str(path.parent), "ls-files", "--error-unmatch", "--", path.name],
                              capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _fold(text: str) -> str:
    """Forward slashes; case-insensitive on Windows."""
    text = text.replace("\\", "/")
    return text.lower() if os.name == "nt" else text


def exempt_rules(exempt: list[str], project_dir: Path) -> tuple[list[str], list[str]]:
    """Exemptions: (prefixes, patterns). A prefix is a path (`{tmp}` - the system temp folder; relative - from the
    project folder). A pattern contains `*`, `?` or `[` and is compared by fnmatch with the absolute path (forward
    slashes) and with each of its parent folders: `*/.claude/errors` and `**/.claude/errors/**` cover files inside."""
    roots: list[str] = []
    globs: list[str] = []
    for raw in exempt:
        raw = str(raw).strip()
        if not raw:
            continue
        if any(c in raw for c in GLOB_CHARS):
            globs.append(_fold(raw))
            continue
        if raw == "{tmp}":
            p = Path(tempfile.gettempdir())
        else:
            p = Path(raw)
            if not p.is_absolute():
                p = project_dir / p
        roots.append(os.path.normcase(os.path.realpath(str(p))))  # realpath: macOS /tmp -> /private/tmp, 8.3 names
    return roots, globs


def is_exempt(path: Path, rules: tuple[list[str], list[str]]) -> bool:
    roots, globs = rules
    target = os.path.normcase(os.path.realpath(str(path)))
    for root in roots:
        try:
            if os.path.commonpath([target, root]) == root:
                return True
        except ValueError:  # different drives
            continue
    if globs:
        cur = _fold(os.path.abspath(str(path)))
        while True:
            if any(fnmatch.fnmatchcase(cur, g) for g in globs):
                return True
            if "/" not in cur or cur.endswith(":/") or cur == "/":
                return False
            cur = cur.rsplit("/", 1)[0] or "/"
    return False


def find_write(cmd: str, cwd: str, project_dir: Path, exempt: list[str]) -> str | None:
    """Refusal text if the command writes a tracked git file outside the exemptions; otherwise None.

    The folder for relative paths is the session folder, and after `cd <folder> && ...` (and `;`) it is that folder:
    this checks what the command will actually write, not what lies next to the session. If the folder cannot be
    established (cd with `$`/`%`, a variable not set by this same command), it is unknown: relative targets are not
    checked until the next cd with a literal path; absolute targets are always checked."""
    text, bodies = split_heredocs(cmd)
    tokens = tokenize(text)
    rules = exempt_rules(exempt, project_dir)
    cur: str | None = str(cwd)
    variables: dict[str, str] = {}
    pairs: list[tuple[str, str, str | None]] = []
    for seg in segments(tokens):
        words = [v for kind, v in seg if kind == "w"]
        if not words:
            continue
        assigned = assignment(words, variables)
        if assigned is not None:
            name, value = assigned
            if value is None:
                variables.pop(name, None)
            else:
                variables[name] = value
            continue
        if words[0].lower() in CD_CMDS:
            if len(words) > 1 and words[1] != "-":
                arg = words[1]
                target = None if "%" in arg else expand(arg, variables)
                moved = resolve(target, cur) if target is not None else None
                cur = str(moved) if moved is not None else None
            continue
        pairs += [(expand(w, variables), "redirect >", cur) for w in redirect_targets(seg)]
        pairs += [(expand(w, variables), how, cur) for w, how in command_targets(seg)]
    pairs += [(w, how, cur) for w, how in python_targets(cmd, bodies)]
    for word, how, base in pairs:
        if word is None:
            continue
        path = resolve(word, base)
        if path is None or is_exempt(path, rules):
            continue
        if tracked(path):
            return (f"write to a tracked git file from shell blocked: {path} (method: {how}). "
                    f"Why: editing from shell bypasses Edit/Write and the hook checks, and parallel sessions "
                    f"do not see it in the diff. The right way: {HOW_TO}.")
    code_hit = nonliteral_code_write(cmd, str(cwd), project_dir, exempt)
    if code_hit is not None:
        path, how = code_hit
        return (f"write to a tracked git file from shell blocked: {path} (method: {how}). "
                f"Why: code run from the shell writes through a variable or an argument, which bypasses Edit/Write "
                f"and the hook checks, and parallel sessions do not see it in the diff. The right way: {HOW_TO}.")
    return None
