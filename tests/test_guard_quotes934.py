"""Task 934: `bash <script>.sh "text"` is not a wrapper of the deletion-by-selection rule.

Only one form changed: bash or sh runs a script (options only -n -x -e -u, a name ending with .sh, no `--` among the
arguments, not lockq.sh, not vm.sh / tjs.sh with run). Its quoted arguments are data. Every other shell in a line
still wraps the whole line, as in 0.10.68.

The expected decisions are written out below; they are the 0.10.68 decisions, except the script-run commands in
SCRIPT_RUN_ALLOWED (refused before, allowed now). Any other change fails the test.
"""
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

import guard  # noqa: E402


def refused(cmd: str) -> bool:
    return any("deletion by selection" in f for f in guard.destructive_findings(cmd))


# Allowed in 0.10.68 and now: quoted text of a plain command is data.
ALLOWED = [
    'grep -E "foo|del" file.txt',
    "grep -E 'foo|del' file.txt",
    'grep -E "foo|Remove-Item" file.txt',
    "rg 'x|Del' src",
    'rg -e "a|Del" .',
    'echo "a | rm b"',
    "echo 'a | rm b'",
    "git commit -m 'fix | del the cache'",
    'git commit -m "fix | ri the cache"',
    'grep -E "x" file | grep -v "a|Del"',
    'grep -E "a" file.txt; echo "b|rm"',
    'bash output/orchestrator/vm.sh status',
    'bash output/orchestrator/vm.sh read out.txt --tail 5',
    'output/orchestrator/vm.sh read "a | rm b"',
    'python -m pytest -q -k "rm | del"',
    'echo "x" | grep -E "a|Del"',
    'echo "tail | rm log" >> notes.txt',
    'git log --oneline | grep -E "rm|del"',
    r'rg "C:\\a\\" src',
    r'grep -E "C:\a\" file.txt',
    r'grep -E "a|rm" "C:\a\b" file.txt',
    'echo "one" "two | rm" "three"',
    'git commit -m "msg with | del inside"',
    'git commit -m "first" -m "second | Remove-Item"',
    'grep -E "a|del" file1 file2 file3',
    'sed -n "1,5p" file | grep "rm|del"',
    'cd repo && grep -E "a|rm" x',
    r'printf "%s | rm\n" a',
    'grep -E "a|rm" file | wc -l',
    'echo "q" > out.txt',
    'cat file | grep "x|del"',
    'rg --glob "*.md" "| del" .',
    'git commit -m "a" && git log --oneline | grep "del"',
    'grep "x" file.txt 2>&1 | grep "rm|del"',
    'echo "two | rm"  "three | del"',
]

# Allowed now, refused in 0.10.68: `bash <script>.sh "text"` runs a script with data arguments.
SCRIPT_RUN_ALLOWED = [
    'bash output/orchestrator/open.sh add 934 x "text | rm text"',
    'bash output/orchestrator/vm.sh read out.txt > out; grep -E "a|rm b" out',
    'bash scripts/tool.sh "arg | Remove-Item"',
    'bash -n scripts/tool.sh && echo "ok | del"',
    'bash open.sh add 934 x "a | rm b"; bash open.sh close 934',
    'bash open.sh add 934 x "one" "two | rm"',
    "bash open.sh add 934 x 'it is | rm'",
]

# Refused in 0.10.68 and now: real pipelines, runners, shells, unclosed quotes, and the lying cases that stay refused
# (a backslash-escaped quote or a line break inside quotes is not read as a quote).
REFUSED = [
    "ls | rm",
    "Get-ChildItem build | Remove-Item",
    "ls | Remove-Item",
    "ls | ri",
    "ls | del",
    'grep "a" file.txt | rm',
    "ls | xargs rm",
    "find . -name x -delete",
    "ls | ForEach-Object { Remove-Item $_ }",
    'bash -c "ls | rm"',
    "sh -c 'ls | rm'",
    'bash -lc "ls | rm"',
    'powershell -Command "Get-ChildItem | Remove-Item"',
    'pwsh -Command "ls | rm"',
    'cmd /c "dir | del x"',
    'ssh host "ls | rm"',
    'wsl sh -c "ls | rm"',
    'bash output/orchestrator/vm.sh run "ls | rm"',
    'bash output/orchestrator/lockq.sh run x q 5 "d" -- sh -c "ls | rm"',
    'grep "a | del',
    'Get-ChildItem "C:\\a\\" | Remove-Item',
    'Get-ChildItem "C:\\a\\" "D:\\b\\" | Remove-Item',
    'Get-ChildItem "C:\\a\\" "D:\\b\\" "E:\\c\\" | Remove-Item',
    r'grep -E "C:\a\" | del" file.txt',
    'grep -E "a\\"|del" file.txt',
    'git commit -m "line one\n| del two"',
    'X=1 bash -c "ls | rm"',
    '(bash -c "ls | rm")',
    'if true; then bash -c "ls | rm"; fi',
    '"C:/Program Files/PowerShell/7/pwsh.exe" -Command "ls | ri"',
    'powershell "gci | ri"',
    'time bash -c "ls | rm"',
    'bash a.sh "x | rm"; bash -c "ls | rm"',
]


def test_allowed_unchanged_and_script_runs_allowed():
    for cmd in ALLOWED + SCRIPT_RUN_ALLOWED:
        assert not refused(cmd), cmd


def test_refused_unchanged():
    for cmd in REFUSED:
        assert refused(cmd), cmd


def test_unclosed_quote_keeps_old_check():
    assert refused('grep "a | del')
    assert not refused('echo "start')
