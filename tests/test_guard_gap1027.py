"""1027: the guard's decision on deletions outside the approved roots, by the form of the command.

Step 1 of the task: a probe that prints the current decision for each form (no real deletion; the guard only reads
the text). The forms are checked by guard.check against a temporary project built as in test_delete_hint1023.py."""
import json
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

from config import load  # noqa: E402
import guard  # noqa: E402

HOST = "bot@192.0.2.10"
OUTSIDE = "C:/Users/x/d"
LINUX_OUT = "/home/u/d"

FORMS = [
    f"rmdir /s /q {OUTSIDE}",
    f"rm -rf {LINUX_OUT}",
    f"if exist {OUTSIDE} rmdir /s /q {OUTSIDE}",
    f"for %f in (a) do rmdir /s /q {OUTSIDE}",
    f"echo {OUTSIDE} | xargs rm -rf",
    f'ssh {HOST} "if exist {OUTSIDE} rmdir /s /q {OUTSIDE}"',
    f'ssh {HOST} "rmdir /s /q {OUTSIDE}"',
    f'cmd /c "rmdir /s /q {OUTSIDE}"',
    f'powershell -Command "Remove-Item -Recurse -Force {OUTSIDE}"',
    f'bash -c "rm -rf {LINUX_OUT}"',
    f"if exist {OUTSIDE} rd /s /q {OUTSIDE}",
    'grep "rm -rf" file.txt',
    'echo "rmdir /s /q C:/Users/x/d"',
    'git commit -m "cleanup: rm -rf /home/u/d"',
    "rm file.txt",
    "cat <<'EOF' > doc.md\nrm -rf /home/u/d\nEOF",
    'grep -rn "Remove-Item -Recurse" hooks',
    'rg "rmdir /s" hooks',
]

# Expected decisions (1027): every deletion of a path outside the approved roots is refused; texts that only mention
# a deletion (search, echo, commit message, heredoc document) pass as before.
EXPECTED_ALLOW = {
    'grep "rm -rf" file.txt',
    'echo "rmdir /s /q C:/Users/x/d"',
    'git commit -m "cleanup: rm -rf /home/u/d"',
    "rm file.txt",
    'grep -rn "Remove-Item -Recurse" hooks',
    'rg "rmdir /s" hooks',
    "cat <<'EOF' > doc.md\nrm -rf /home/u/d\nEOF",
}


def _cfg(tmp_path: Path):
    proj = tmp_path / "proj"
    (proj / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    (proj / "output" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({"hooks": {"model_extensions": ["stl"]}}),
                                                     encoding="utf-8")
    c = load(proj)
    c.path("hooks.delete_allow_file").write_text(
        "remote: bot@192.0.2.10 C:/work/\n" + str(proj / "scratch").replace("\\", "/") + "/\n", encoding="utf-8")
    return c


def test_deletion_outside_roots_is_refused_in_every_form(tmp_path):
    c = _cfg(tmp_path)
    for cmd in FORMS:
        ok, reason = guard.check(cmd, c)
        assert ok == (cmd in EXPECTED_ALLOW), (cmd, reason)


def test_deletion_after_control_word_is_refused_not_passed(tmp_path):
    c = _cfg(tmp_path)
    for cmd in (f"if exist {OUTSIDE} rmdir /s /q {OUTSIDE}",
                f"if exist {OUTSIDE} rd /s /q {OUTSIDE}",
                f'ssh {HOST} "if exist {OUTSIDE} rmdir /s /q {OUTSIDE}"',
                f"for %f in (a) do rmdir /s /q {OUTSIDE}"):
        ok, reason = guard.check(cmd, c)
        assert not ok and "recursive deletion" in reason, (cmd, reason)
