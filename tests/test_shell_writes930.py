"""0.10.68 (task 930): code run from the shell writes a tracked git file through a variable or an argument.

Two real forms got past guard.shell_repo_writes in the last sessions: a heredoc run by an interpreter held in a
variable (`"$python_bin" - <<'EOF'`) with `open(p, "w")` where p is a variable, and a script written by a heredoc
and run in the same command, whose write goes through `Path(arg).write_bytes(...)`. The forms below are the same
shapes with neutral names. The checks are the deny rule's find_write and the ask rule's find_interpreter_write.
"""
import subprocess
import sys
from pathlib import Path

import pytest

IMPL = Path(__file__).resolve().parents[1] / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import shell_repo_writes as srw  # noqa: E402

EXEMPT = ["output"]
PY = "/opt/venv/Scripts/python.exe"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture()
def proj(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    (root / "pyproject.toml").write_text('version = "1"\n', encoding="utf-8")
    (root / "notes.txt").write_text("b\n", encoding="utf-8")
    (root / "README.md").write_text("a\n", encoding="utf-8")
    (root / "pkg" / "static").mkdir(parents=True)
    (root / "pkg" / "static" / "app.js").write_text("x\n", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts" / "check.py").write_text("y\n", encoding="utf-8")
    (root / "output").mkdir()
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "init")
    return root


def denied(proj: Path, cmd: str) -> str | None:
    return srw.find_write(cmd, str(proj), proj, EXEMPT)


def asked(proj: Path, cmd: str) -> str | None:
    return srw.find_interpreter_write(cmd, str(proj), proj, EXEMPT)


# Form 1: the interpreter is a variable, the path is a variable (heredoc into `python -`).
VARIABLE_INTERPRETER = (
    'cd "{root}" && python_bin="' + PY + '"; "$python_bin" - <<\'EOF\'\n'
    'import re\np = "pyproject.toml"\ns = open(p, encoding="utf-8").read()\n'
    's2 = re.sub("1", "2", s)\n'
    'open(p, "w", encoding="utf-8", newline="\\n").write(s2)\nEOF\n'
)

# Form 2: a script written by a heredoc to output/ and run in the same command; the write is an argument path.
# The literal file names are in the code, the write API is Path(...).write_bytes.
HEREDOC_THEN_RUN = (
    "cd {root}; cat > output/edit.py <<'EOF'\n"
    "from pathlib import Path\nS = \"pkg/static/\"\n"
    "def sub(path, old, new):\n"
    "    p = Path(path); b = p.read_bytes(); t = b.decode(\"utf-8\")\n"
    "    p.write_bytes(t.replace(old, new).encode(\"utf-8\"))\n"
    "sub(S + \"app.js\", \"x\", \"z\")\n"
    "EOF\n"
    + PY + " -I output/edit.py && git diff --stat\n"
)

# Form 3: a pathlib write with a variable receiver.
PATHLIB_VARIABLE = (
    "cd {root} && python - <<'EOF'\nfrom pathlib import Path\n"
    "p = Path('scripts/check.py')\nt = p.read_text(encoding='utf-8')\n"
    "p.write_text(t + '\\n', encoding='utf-8')\nEOF\n"
)

BLOCKED = [VARIABLE_INTERPRETER, HEREDOC_THEN_RUN, PATHLIB_VARIABLE]

# Ten ordinary commands in the shape of the journals: reads, tests, writes into output/ and untracked files,
# a script run without write code in the command, and heredocs that only read.
NORMAL = [
    "git diff --stat",
    "git log --oneline -5",
    "sed -n 1,20p notes.txt",
    PY + " -m pytest -q tests/test_example.py",
    PY + " scripts/check.py --help",
    "echo hi > output/run.log",
    "cat > output/scratch.py <<'EOF'\nprint('ok')\nEOF\n",
    PY + " -I output/scratch.py",
    "cd {root} && python - <<'EOF'\nfrom pathlib import Path\nprint(Path('README.md').read_text())\nEOF\n",
    "cd {root} && python_bin=\"" + PY + "\"; \"$python_bin\" - <<'EOF'\nimport json\n"
    "print(json.dumps({'a': 1}))\nEOF\n",
]


def fill(template: str, proj: Path) -> str:
    # replace, not str.format: the commands contain Python dict braces
    return template.replace("{root}", str(proj))


@pytest.mark.parametrize("template", BLOCKED)
def test_form_is_denied(proj, template):
    cmd = fill(template, proj)
    assert denied(proj, cmd), cmd[:120]


@pytest.mark.parametrize("template", NORMAL)
def test_ordinary_command_passes(proj, template):
    cmd = fill(template, proj)
    assert denied(proj, cmd) is None, cmd[:120]
    assert asked(proj, cmd) is None, cmd[:120]


def test_variable_form_is_asked_too(proj):
    assert asked(proj, fill(VARIABLE_INTERPRETER, proj))


def test_refusal_text_is_english_and_names_edit_write(proj):
    reason = denied(proj, fill(VARIABLE_INTERPRETER, proj))
    assert reason and "Edit/Write" in reason and "pyproject.toml" in reason


def test_literal_read_of_tracked_file_is_not_a_write(proj):
    cmd = "python - <<'EOF'\nfrom pathlib import Path\nprint(Path('pyproject.toml').read_text())\n" \
          "out = Path('output/copy.txt')\nout.write_text('x')\nEOF\n"
    assert denied(proj, cmd) is None


def test_broken_command_is_fail_open(proj):
    # an unclosed quote and a heredoc without its end: no exception, the command passes
    assert srw.find_write("echo \"unclosed", str(proj), proj, EXEMPT) is None
    srw.find_interpreter_write("python - <<'EOF'\nopen(\"pyproject.toml\", 'w", str(proj), proj, EXEMPT)
