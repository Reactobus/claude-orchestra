# LOCAL-OK: light plugin tests (small temporary folders), vm.sh does not sync claude-orchestra
"""Forbidden roots and the agent's zones (0.10.49).

hooks.own_test_forbidden drops registry lines under its roots. A line of agent-created.jsonl (the agent's own files,
0.10.48) that lies strictly inside one of hooks.own_test_zones is not dropped: the owner's narrow zone outranks the wide
ban. A line of own-test-files.txt under a forbidden root is still dropped, and so is an agent line outside the zones.
"""
import json
import sys
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import agent_registry  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402


def _cfg(proj, zone, forbidden):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    settings = {"hooks": {"own_test_zones": [str(zone)],
                          "own_test_forbidden": [str(forbidden)],
                          "model_extensions": ["stl", "blend"],  # a file outside the zone is a protected model file
                          "own_test_extensions": ["stl", "blend", "png", "json", "gz"]}}
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    return config.load(proj)


def _setup(tmp_path):
    """forbidden root = `vault` (the owner's wide ban), zone = `vault/Blender` inside it."""
    vault = tmp_path / "vault"
    zone = vault / "Blender"
    zone.mkdir(parents=True)
    cfg = _cfg(tmp_path / "proj", zone, vault)
    return cfg, vault, zone


def _rm(path):
    return f'rm "{path}"'


def test_own_file_in_zone_under_forbidden_root_is_allowed(tmp_path):
    cfg, vault, zone = _setup(tmp_path)
    new = zone / "scene.blend"
    new.write_bytes(b"blend")
    assert agent_registry.record(cfg, str(new), "Write") is True
    assert guard.check(_rm(new), cfg, str(tmp_path), None)[0] is True


def test_agent_line_under_forbidden_root_outside_zone_is_refused(tmp_path):
    cfg, vault, zone = _setup(tmp_path)
    outside = vault / "Library" / "model.blend"  # under the ban, not in the zone
    outside.parent.mkdir()
    outside.write_bytes(b"blend")
    agent_registry._write(cfg, [{"path": str(outside), "by": "Write", "at": "x"}])
    assert guard.check(_rm(outside), cfg, str(tmp_path), None)[0] is False


def test_own_test_files_line_under_forbidden_root_is_refused(tmp_path):
    cfg, vault, zone = _setup(tmp_path)
    inside = zone / "listed.blend"
    inside.write_bytes(b"blend")
    registry = cfg.path("paths.state_dir") / "own-test-files.txt"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(str(inside) + "\n", encoding="utf-8")
    assert guard.check(_rm(inside), cfg, str(tmp_path), None)[0] is False
