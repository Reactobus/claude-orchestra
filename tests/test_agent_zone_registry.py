# LOCAL-OK: light plugin tests (small temporary folders), vm.sh does not sync claude-orchestra
"""Files and folders the agent creates in its own zones (0.10.48): the registry, the Blender MCP hooks, the guard.

Zones (hooks.own_test_zones) and extensions (hooks.own_test_extensions) are set in the project's orchestra.json. The
agent's new file in a zone with an own extension may be deleted by a plain rm once it is recorded; a file that existed
before the record, a file outside the zones, a mask and a folder with a file the agent did not create are refused.
The Blender MCP call (mcp__blender__execute_blender_code) is recorded through blender_registry.py: pre notes the paths
that do not exist yet, post records those that now exist.
"""
import json
import sys
from pathlib import Path

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import agent_registry  # noqa: E402
import blender_registry  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402


def _cfg(proj, zone):
    (proj / ".claude").mkdir(parents=True, exist_ok=True)
    settings = {"hooks": {"own_test_zones": [str(zone)],
                          "own_test_extensions": ["stl", "blend", "png", "json", "gz"]}}
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    return config.load(proj)


def _setup(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    zone = tmp_path / "zone"
    zone.mkdir()
    (zone / "owner.stl").write_bytes(b"owner model")  # the owner's file, present before anything
    return _cfg(proj, zone), zone


def _rm(path):
    return f'rm "{path}"'


def test_blender_new_file_in_zone_is_recorded_and_plain_rm_allowed(tmp_path):
    cfg, zone = _setup(tmp_path)
    new = zone / "agent_scene.blend"
    code = f'import bpy\nbpy.ops.wm.save_as_mainfile(filepath=r"{new}")\n'
    data = {"tool_name": "mcp__blender__execute_blender_code", "tool_use_id": "tu1", "tool_input": {"code": code}}
    assert blender_registry.pre(data, cfg) is True
    new.write_bytes(b"blend")  # the Blender call creates it
    assert blender_registry.post(data, cfg) == [str(new)]
    assert str(new) in agent_registry.read_paths(cfg)
    assert guard.check(_rm(new), cfg, str(tmp_path), None)[0] is True


def test_blender_file_that_existed_before_the_call_is_not_recorded(tmp_path):
    cfg, zone = _setup(tmp_path)
    owner = zone / "owner.stl"
    code = f'bpy.ops.export_mesh.stl(filepath=r"{owner}")'
    data = {"tool_name": "mcp__blender__execute_blender_code", "tool_use_id": "tu2", "tool_input": {"code": code}}
    assert blender_registry.pre(data, cfg) is False  # nothing missing: nothing pending
    assert blender_registry.post(data, cfg) == []
    assert agent_registry.read_paths(cfg) == []
    assert guard.check(_rm(owner), cfg, str(tmp_path), None)[0] is False


def test_blender_file_outside_zones_is_not_recorded(tmp_path):
    cfg, zone = _setup(tmp_path)
    outside = tmp_path / "elsewhere" / "scene.blend"
    code = f'bpy.ops.wm.save_as_mainfile(filepath=r"{outside}")'
    data = {"tool_name": "mcp__blender__execute_blender_code", "tool_use_id": "tu3", "tool_input": {"code": code}}
    assert blender_registry.pre(data, cfg) is False
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"blend")
    assert blender_registry.post(data, cfg) == []
    assert agent_registry.read_paths(cfg) == []


def test_blender_post_without_pre_records_nothing(tmp_path):
    cfg, zone = _setup(tmp_path)
    new = zone / "no_pre.blend"
    new.write_bytes(b"blend")
    data = {"tool_name": "mcp__blender__execute_blender_code", "tool_use_id": "tu4", "tool_input": {"code": ""}}
    assert blender_registry.post(data, cfg) == []
    assert agent_registry.read_paths(cfg) == []


def test_write_in_zone_with_own_extension_is_recorded(tmp_path):
    cfg, zone = _setup(tmp_path)
    new = zone / "made.png"
    new.write_bytes(b"png")
    assert agent_registry.record(cfg, str(new), "Write") is True
    assert guard.check(_rm(new), cfg, str(tmp_path), None)[0] is True


def test_zone_file_with_own_extension_not_in_registry_needs_yes(tmp_path):
    cfg, zone = _setup(tmp_path)
    user = zone / "user_render.png"
    user.write_bytes(b"png")
    assert guard.check(_rm(user), cfg, str(tmp_path), None)[0] is False


def test_recorded_file_outside_zone_is_refused_by_record(tmp_path):
    cfg, zone = _setup(tmp_path)
    outside = tmp_path / "other.json"
    outside.write_text("{}", encoding="utf-8")
    assert agent_registry.record(cfg, str(outside), "Write") is False


def test_mask_in_zone_is_refused_even_with_recorded_files(tmp_path):
    cfg, zone = _setup(tmp_path)
    new = zone / "one.blend"
    new.write_bytes(b"blend")
    agent_registry.record(cfg, str(new), "Write")
    mask = f"{zone}/*.blend"
    assert guard.check(_rm(mask), cfg, str(tmp_path), None)[0] is False


def test_folder_created_by_agent_is_deleted_recursively(tmp_path):
    cfg, zone = _setup(tmp_path)
    folder = zone / "run_01"
    folder.mkdir()
    for name in ("a.blend", "b.png"):
        (folder / name).write_bytes(b"x")
        assert agent_registry.record(cfg, str(folder / name), "Write") is True
    assert agent_registry.record_folder(cfg, str(folder), "Write") is True
    assert guard.check(f'rm -rf "{folder}"', cfg, str(tmp_path), None)[0] is True


def test_folder_with_a_file_the_agent_did_not_create_is_refused(tmp_path):
    cfg, zone = _setup(tmp_path)
    folder = zone / "run_02"
    folder.mkdir()
    (folder / "a.blend").write_bytes(b"x")
    agent_registry.record(cfg, str(folder / "a.blend"), "Write")
    agent_registry.record_folder(cfg, str(folder), "Write")
    (folder / "owner_note.json").write_text("{}", encoding="utf-8")  # added later, not the agent's
    assert guard.check(f'rm -rf "{folder}"', cfg, str(tmp_path), None)[0] is False


def test_recursive_mask_in_zone_is_refused(tmp_path):
    cfg, zone = _setup(tmp_path)
    folder = zone / "run_03"
    folder.mkdir()
    (folder / "a.blend").write_bytes(b"x")
    agent_registry.record(cfg, str(folder / "a.blend"), "Write")
    agent_registry.record_folder(cfg, str(folder), "Write")
    assert guard.check(f'rm -rf "{zone}/*"', cfg, str(tmp_path), None)[0] is False
