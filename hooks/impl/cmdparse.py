"""Command parser for the guard (guard.py): a linear, shell-like tokenizer.

expand(text) returns pipelines. A pipeline is a list of stages (split by `|`); a stage is a list of words.
A word is a tuple (text, dyn, redir):
  text  - the word with quotes and escapes removed;
  dyn   - the word has a substitution ($ or a backtick outside single quotes), so its value is unknown;
  redir - the word is a redirection target (`> file`, `< file`).
Pipelines are split by `;`, `&`, `&&`, `||`, newline, parentheses and backticks.

Commands run inside wrappers (sh/bash/zsh/dash/ksh -c, cmd /c, powershell/pwsh -Command, eval, ssh host ...) and
inside `$( )` / backticks are parsed too, one level per nesting, at most MAX_DEPTH levels. Deeper nesting, or an
encoded PowerShell command, yields a stage whose head is OPAQUE: the guard refuses it.
The time is linear in the length of the text (each level re-reads only its own substring).
"""
from __future__ import annotations

import re

MAX_DEPTH = 4
OPAQUE = "opaque_command"  # a plain word: the tokenizer must not read it as a redirection
Word = tuple  # (text: str, dyn: bool, redir: bool)

PREFIX = {"sudo", "doas", "env", "nohup", "time", "exec", "command", "builtin", "nice", "timeout", "xargs",
          "stdbuf", "unbuffer"}
# options of prefix commands that take a value in the next word (sudo -u root, nice -n 5, xargs -I {})
SKIP_VALUE = {"-u", "-g", "-C", "-p", "-n", "-s", "-k", "-r", "-t", "-T", "-U", "-h", "-I", "-L", "-P", "-d", "-E"}
ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
NUMBER = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
SH = {"sh", "bash", "zsh", "dash", "ksh"}
PS_COMMAND = re.compile(r"^-(?:c|co|com|comm|comma|comman|command)$", re.I)
PS_ENCODED = re.compile(r"^-(?:e|ec|enc|enco|encod|encode|encoded|encodedc\w*)$", re.I)
SSH_WITH_ARG = set("bcDEeFIiJLlmOoPpQRSWw")
# shell reserved words that stand before a command in a stage: `if git ...`, `then git ...`, `do rm ...`, `! git ...`
RESERVED = {"if", "then", "elif", "else", "do", "while", "until", "!", "coproc", "function", "case", "esac",
            "try", "catch", "finally", "foreach"}


def head_name(text: str) -> str:
    """Command name: the last path part, lower case, without .exe (C:\\Git\\git.exe -> git)."""
    name = re.split(r"[/\\]", text)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def head_args(words: list) -> tuple[str, list, bool]:
    """(command name, words after it, dyn_head). Skips assignments and prefix commands (sudo, env, xargs ...).
    A head that is a substitution gives dyn_head=True and the raw text as the name."""
    i = 0
    while i < len(words):
        text, dyn, _ = words[i]
        if ASSIGN.match(text):
            i += 1
            continue
        name = head_name(text)
        if text in RESERVED and not dyn:
            i += 1
            continue
        if name in PREFIX and not dyn:
            i += 1
            while i < len(words):
                t = words[i][0]
                if (t.startswith("-") and len(t) > 1) or NUMBER.match(t) or ASSIGN.match(t):
                    # `sudo -n` is "non-interactive" and takes no value (`nice -n 5` does): 0.10.60
                    takes = t in SKIP_VALUE and not (t == "-n" and name in ("sudo", "doas"))
                    i += 1 + (1 if takes else 0)
                else:
                    break
            continue
        if dyn:
            return text, words[i + 1:], True
        return name, words[i + 1:], False
    return "", [], False


def _subst_bodies(text: str) -> list[str]:
    """Bodies of `$( ... )` and backtick substitutions (also inside double quotes). Linear: scans jump past."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("$(", i):
            depth, j = 0, i + 1
            while j < n:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            out.append(text[i + 2:j])
            i = j + 1
        elif text[i] == "`":
            j = text.find("`", i + 1)
            if j < 0:
                j = n
            out.append(text[i + 1:j])
            i = j + 1
        else:
            i += 1
    return out


def _pipelines(text: str) -> list[list[list[Word]]]:
    pipes: list = []
    pipe: list = []
    stage: list = []
    buf: list[str] = []
    st = {"dyn": False, "redir": False, "word": False}

    def word_end():
        if st["word"]:
            stage.append((''.join(buf), st["dyn"], st["redir"]))
            st["redir"] = False
        buf.clear()
        st["dyn"] = False
        st["word"] = False

    def stage_end():
        word_end()
        if stage:
            pipe.append(stage[:])
        stage.clear()
        st["redir"] = False

    def pipe_end():
        stage_end()
        if pipe:
            pipes.append(pipe[:])
        pipe.clear()

    quote = ""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = ""
            else:
                buf.append(c)
            i += 1
            continue
        if quote == '"':
            if c == '"':
                quote = ""
            elif c == "\\" and i + 1 < n and text[i + 1] in '"\\':
                buf.append(text[i + 1])
                i += 2
                continue
            else:
                if c in "$`":
                    st["dyn"] = True
                buf.append(c)
            i += 1
            continue
        if c in "'\"":
            quote = c
            st["word"] = True
            i += 1
            continue
        if c == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            buf.append(c)  # a backslash is kept: Windows paths are written unquoted
            st["word"] = True
            i += 1
            continue
        if c in " \t\r":
            word_end()
        elif c in "\n;":
            pipe_end()
        elif c == "#" and not st["word"]:
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif c == "|":
            if i + 1 < n and text[i + 1] == "|":
                pipe_end()
                i += 2
                continue
            stage_end()
        elif c == "&":
            if i + 1 < n and text[i + 1] == ">":  # &> file
                word_end()
                st["redir"] = True
                i += 2
                continue
            if i > 0 and text[i - 1] == ">":  # >&2: a descriptor, not a separator
                i += 1
                continue
            pipe_end()
        elif c in "()`":
            pipe_end()
        elif c in "{}" and not st["word"] and (i + 1 >= n or text[i + 1] in " \t\r\n;)"):
            pipe_end()  # a brace block word ({ ... }, `try { ... }`) separates commands, as ( ) does
        elif c in "<>":
            # 0.10.63 (task 676): `2>&1`, `1>file`: a digit word glued to a redirection is a file descriptor, not an argument
            if st["word"] and buf and all(ch.isdigit() for ch in buf):
                buf.clear()
                st["word"] = False
            word_end()
            st["redir"] = True
        else:
            if c == "$":
                st["dyn"] = True
            buf.append(c)
            st["word"] = True
        i += 1
    pipe_end()
    return pipes


def _inner(stage: list[Word]) -> list[str]:
    """Texts that the stage runs as commands (wrapper arguments); empty for ordinary commands."""
    name, args, dyn_head = head_args(stage)
    texts = [w[0] for w in args]
    if dyn_head:
        return []
    if name in SH:
        for k, t in enumerate(texts):
            if t.startswith("-") and not t.startswith("--") and "c" in t[1:]:
                return texts[k + 1:k + 2]
        return []
    if name == "cmd":
        for k, t in enumerate(texts):
            if t.lower() in ("/c", "/k", "/r"):
                return [" ".join(texts[k + 1:])]
        return []
    if name in ("powershell", "pwsh"):
        for k, t in enumerate(texts):
            if PS_ENCODED.match(t):
                return [OPAQUE]
            if PS_COMMAND.match(t):
                return [" ".join(texts[k + 1:])]
        return []
    if name == "eval":
        return [" ".join(texts)]
    if name == "ssh":
        k = 0
        while k < len(texts) and texts[k].startswith("-"):
            k += 2 if (len(texts[k]) == 2 and texts[k][1] in SSH_WITH_ARG) else 1
        return [" ".join(texts[k + 1:])] if k + 1 < len(texts) else []
    return []


def expand(text: str, depth: int = 0) -> list[list[list[Word]]]:
    """All pipelines of the text, including those run by wrappers and substitutions (nested up to MAX_DEPTH)."""
    if depth > MAX_DEPTH:
        return [[[(OPAQUE, False, False)]]]
    pipes = _pipelines(text)
    out = list(pipes)
    if "$(" in text or "`" in text:
        for body in _subst_bodies(text):
            out += expand(body, depth + 1)
    for pipe in pipes:
        for stage in pipe:
            for inner in _inner(stage):
                out += expand(inner, depth + 1)
    return out
