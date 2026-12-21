# LOCAL-OK: light plugin tests (synthetic transcripts, no network, no real host)
"""guard.py: reboot of a listed host over ssh (0.10.57, task 841).

A reboot or shutdown of a host listed in `guard.reboot_hosts` (address or user@address) is lifted by the owner's yes in
chat that names that host, one yes per command. Everything else in the disk-and-reboot class keeps the hard refusal:
a local shutdown, a host outside the list, a second command in the same line, a disk operation.
Addresses are documentation addresses (192.0.2.x).
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import config  # noqa: E402
import guard  # noqa: E402

LISTED = "192.0.2.10"
OTHER = "192.0.2.99"
REBOOT = 'ssh -i ~/.ssh/worker bot@192.0.2.10 "shutdown /r /fw /t 5"'


def _cfg(tmp_path, hosts=("bot@192.0.2.10", "192.0.2.11")):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    settings = {"guard": {"reboot_hosts": list(hosts)}}
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    return config.load(proj)


def _stamp(minutes_ago):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def _transcript(tmp_path, text):
    rec = {"type": "user", "timestamp": _stamp(2), "origin": {"kind": "human"},
           "message": {"role": "user", "content": text}}
    path = tmp_path / "session.jsonl"
    path.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    return str(path)


def _check(cfg, tr, cmd):
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "permission_mode": "bypassPermissions",
               "transcript_path": tr}
    return guard.check(cmd, cfg, None, payload)


def test_listed_host_with_yes_naming_it_is_lifted(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {LISTED} into the BIOS")
    ok, reason = _check(cfg, tr, REBOOT)
    assert ok, reason


def test_listed_host_without_yes_is_refused_with_the_hint(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, "check the boot order")
    ok, reason = _check(cfg, tr, REBOOT)
    assert not ok
    assert "names the address " + LISTED in reason


def test_yes_naming_another_host_does_not_lift(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {OTHER}")
    ok, _ = _check(cfg, tr, REBOOT)
    assert not ok


def test_yes_without_the_host_in_the_list_is_refused(tmp_path):
    cfg = _cfg(tmp_path, hosts=())
    tr = _transcript(tmp_path, f"yes, reboot {LISTED}")
    ok, reason = _check(cfg, tr, REBOOT)
    assert not ok
    assert "reboot" in reason


def test_local_shutdown_is_refused_even_with_yes(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {LISTED}")
    ok, _ = _check(cfg, tr, "shutdown /r /t 5")
    assert not ok


def test_second_command_in_the_same_line_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {LISTED}")
    cmd = 'ssh bot@192.0.2.10 "shutdown /r /t 5"; ssh bot@192.0.2.10 "Remove-Item -Recurse C:/x"'
    ok, _ = _check(cfg, tr, cmd)
    assert not ok


def test_remote_disk_operation_on_listed_host_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {LISTED}")
    ok, _ = _check(cfg, tr, 'ssh bot@192.0.2.10 "Format-Volume -DriveLetter D"')
    assert not ok


def test_remote_power_off_by_cmdlet_with_yes_is_lifted(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {LISTED}")
    ok, reason = _check(cfg, tr, 'ssh bot@192.0.2.10 "Restart-Computer -Force"')
    assert ok, reason


def test_yes_is_spent_by_one_command(tmp_path):
    cfg = _cfg(tmp_path)
    tr = _transcript(tmp_path, f"yes, reboot {LISTED}")
    assert _check(cfg, tr, REBOOT)[0]
    # a second reboot of the same host needs a new yes: the first one spent this evidence (owner_approval.consume)
    assert not _check(cfg, tr, REBOOT)[0]
