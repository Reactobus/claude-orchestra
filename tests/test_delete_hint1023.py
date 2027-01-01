"""0.10.74 (task 1023): a refused recursive deletion whose paths are all inside approved roots names a ready command.

The decision does not change: the hint is a proposal, the guard shows it only when it passes the same check.
Cases: the command written with `-i <key>`, with `&`, with a variable and with a trailing comment; the ready command
passes; a foreign host, `..`, a path outside the root and a mix of approved and foreign paths keep the old refusal."""
import json
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "hooks" / "impl"))

from config import DEFAULTS as PLUGIN_DEFAULTS, load  # noqa: E402
import deletion  # noqa: E402
import guard  # noqa: E402

OLD = "recursive deletion requires explicit user confirmation"
HOST = "bot@192.0.2.10"
REMOTE_LINE = "remote: bot@192.0.2.10 C:/work/"


def _cfg(tmp_path: Path):
    proj = tmp_path / "proj"
    (proj / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    (proj / "output" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (proj / ".claude" / "orchestra.json").write_text(json.dumps({"hooks": {"model_extensions": ["stl"]}}),
                                                     encoding="utf-8")
    c = load(proj)
    c.path("hooks.delete_allow_file").write_text(REMOTE_LINE + "\n" + str(proj / "scratch").replace("\\", "/") + "/\n",
                                                 encoding="utf-8")
    return c, proj


def _check(tmp_path, cmd):
    c, _ = _cfg(tmp_path)
    return guard.check(cmd, c)


def test_four_records_of_the_case_blocked_with_ready_command(tmp_path):
    want = f"`ssh {HOST} 'rmdir /s /q C:/work/sccache'`"
    cases = [
        f'ssh -i C:/keys/id_ed25519 {HOST} "rmdir /s /q C:/work/sccache"',
        f'ssh {HOST} "rmdir /s /q C:/work/sccache" & echo done',
        f'D=C:/work/sccache; ssh {HOST} "rmdir /s /q $D"',
        f'ssh {HOST} "rmdir /s /q C:/work/sccache" # cleanup',
    ]
    for cmd in cases:
        ok, reason = _check(tmp_path, cmd)
        assert not ok, cmd
        assert want in reason, (cmd, reason)


def test_ready_command_itself_passes(tmp_path):
    ok, reason = _check(tmp_path, f"ssh {HOST} 'rmdir /s /q C:/work/sccache'")
    assert ok, reason


def test_linux_host_with_port_gets_rm_form(tmp_path):
    c, _ = _cfg(tmp_path)
    c.path("hooks.delete_allow_file").write_text("remote: ci@10.0.0.10 2222 /tmp/cl\n", encoding="utf-8")
    ok, reason = guard.check('ssh -p 2222 ci@10.0.0.10 "rm -rf /tmp/cl346" & date', c)
    assert not ok and "`ssh -p 2222 ci@10.0.0.10 'rm -rf /tmp/cl346'`" in reason, reason
    assert guard.check("ssh -p 2222 ci@10.0.0.10 'rm -rf /tmp/cl346'", c)[0]


def test_old_refusal_for_foreign_host_dotdot_outside_and_mixed(tmp_path):
    cases = [
        f'ssh bot@10.9.9.9 "rmdir /s /q C:/work/sccache"',
        f'ssh {HOST} "rmdir /s /q C:/work/a/../../Users"',
        f'ssh {HOST} "rmdir /s /q C:/Users/x"',
        f'ssh {HOST} "rmdir /s /q C:/work/a" & ssh {HOST} "rmdir /s /q C:/Users/x"',
        f'ssh {HOST} "rmdir /s /q $DIR"',
    ]
    for cmd in cases:
        ok, reason = _check(tmp_path, cmd)
        # no ready command is offered; the refusal is the old one (for `..` an earlier check may answer first)
        assert not ok and "` ; `" not in reason and f"'rmdir /s /q" not in reason and f"'rm -rf" not in reason, (cmd, reason)


def test_local_path_gets_local_command(tmp_path):
    _, proj = _cfg(tmp_path)
    root = str(proj / "scratch").replace("\\", "/")
    ok, reason = _check(tmp_path, f"rm -rf {root}/old # note")
    assert not ok and f"`rm -rf {root}/old`" in reason, reason


def test_hint_candidates_parse_only_paths():
    assert deletion.hint_candidates(f'ssh -i C:/keys/k {HOST} "rmdir /s /q C:/work/a"') == \
        [f"ssh {HOST} 'rmdir /s /q C:/work/a'"]
    assert deletion.hint_candidates(f'ssh {HOST} "rmdir /s /q $D"') == []


CORPUS = [
    f'ssh {HOST} "rmdir /s /q C:/work/sccache"',
    f'ssh -i C:/keys/id_ed25519 {HOST} "rmdir /s /q C:/work/sccache"',
    f'ssh {HOST} "rmdir /s /q C:/work/sccache" & echo done',
    f'D=C:/work/sccache; ssh {HOST} "rmdir /s /q $D"',
    f'ssh {HOST} "rmdir /s /q C:/work/sccache" # cleanup',
    f'ssh {HOST} "rmdir /s /q C:/work"',
    f'ssh {HOST} "rmdir /s /q C:/work/a/../../Users"',
    f'ssh {HOST} "rmdir /s /q C:/Users/x"',
    f'ssh {HOST} "rmdir /s /q C:/work/a" & ssh {HOST} "rmdir /s /q C:/Users/x"',
    'ssh bot@10.9.9.9 "rmdir /s /q C:/work/sccache"',
    "ssh ci@10.0.0.10 'rm -rf /tmp/t1'",
    "rm -rf /tmp/x",
    "rm -rf C:/x",
    "rm file.txt",
]


def test_hint_never_changes_the_decision(tmp_path, monkeypatch):
    """Old and new decision on the whole corpus: the hint changes only the reason, never allowed/refused."""
    c, _ = _cfg(tmp_path)
    new = {cmd: guard.check(cmd, c)[0] for cmd in CORPUS}
    monkeypatch.setattr(guard, "_delete_hint", lambda *a, **k: [])  # the old behaviour: no suggestion
    old = {cmd: guard.check(cmd, c)[0] for cmd in CORPUS}
    assert new == old


FOREIGN = "C:/work/models"


def test_other_command_on_foreign_path_in_same_text_gives_no_hint(tmp_path):
    """0.10.74 fix (task 1023): only the deletion's own arguments are suggested. A path of dir, if exist, type or copy
    that the deletion does not remove blocks the suggestion; the refusal text must not name the foreign path."""
    cases = [
        f'ssh {HOST} "rmdir /s /q C:/work/a & dir {FOREIGN}"',
        f'ssh {HOST} "rmdir /s /q C:/work/a & if exist {FOREIGN} echo x"',
        f'ssh {HOST} "rmdir /s /q C:/work/a & type {FOREIGN}/x.txt"',
        f'ssh {HOST} "rmdir /s /q C:/work/a & copy {FOREIGN}/x C:/work/b"',
        f'ssh {HOST} "rmdir /s /q C:/work/a" & ssh {HOST} "dir {FOREIGN}"',
        f'M={FOREIGN}; ssh {HOST} "rmdir /s /q C:/work/a"',
    ]
    for cmd in cases:
        assert deletion.hint_candidates(cmd) == [], cmd
        ok, reason = _check(tmp_path, cmd)
        assert not ok and FOREIGN not in reason, (cmd, reason)


def test_same_path_in_check_command_is_not_foreign():
    cmd = f'ssh {HOST} "if exist C:/work/a rmdir /s /q C:/work/a"'
    assert deletion.hint_candidates(cmd) == [f"ssh {HOST} 'rmdir /s /q C:/work/a'"]


def test_cd_before_deletion_is_working_folder_not_target(tmp_path):
    cmd = f'cd /d C:/work/x && ssh {HOST} "rmdir /s /q C:/work/x/sub"'
    assert deletion.hint_candidates(cmd) == [f"ssh {HOST} 'rmdir /s /q C:/work/x/sub'"]
    ok, reason = _check(tmp_path, cmd)
    assert not ok and f"`ssh {HOST} 'rmdir /s /q C:/work/x/sub'`" in reason and FOREIGN not in reason


def test_variable_used_by_deletion_counts_unused_one_blocks():
    assert deletion.hint_candidates(f'D=C:/work/a; ssh {HOST} "rmdir /s /q $D"') == \
        [f"ssh {HOST} 'rmdir /s /q C:/work/a'"]
    assert deletion.hint_candidates(f'E={FOREIGN}; D=C:/work/a; ssh {HOST} "rmdir /s /q $D"') == []


FLAG = "C:/work/flag"


def test_if_exist_on_other_path_before_deletion_gives_no_hint(tmp_path):
    """0.10.74 fix (task 1023): the path before the deletion word is another command's; only the text from the deletion
    on is suggested. Local and inside ssh."""
    cases = [
        f"if exist {FLAG} rmdir /s /q C:/work/a",
        f'ssh {HOST} "if exist {FLAG} rmdir /s /q C:/work/a"',
        f"for %f in ({FLAG}) do rmdir /s /q C:/work/a",
        f"echo {FLAG} | xargs rmdir /s /q C:/work/a",
    ]
    for cmd in cases:
        assert deletion.hint_candidates(cmd) == [], cmd
    # 1027: the guard refuses these too (the deletion after the control word is seen); the reason names no ready command.
    for cmd in cases:
        ok, reason = _check(tmp_path, cmd)
        assert not ok and "`rmdir /s /q" not in reason, (cmd, reason)


def test_if_exist_same_path_as_deletion_gives_hint():
    assert deletion.hint_candidates("if exist C:/work/a rmdir /s /q C:/work/a") == ["rmdir /s /q C:/work/a"]
    assert deletion.hint_candidates(f'ssh {HOST} "if exist C:/work/a rmdir /s /q C:/work/a"') == \
        [f"ssh {HOST} 'rmdir /s /q C:/work/a'"]
