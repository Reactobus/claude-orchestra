"""Test artifacts of the agent (0.10.42): artifacts.py record and clean, the guard's exception, artifact_question.py.

Covered: add accepts a path inside artifacts.roots and refuses a model file, a mask, `..`, a path outside the roots and a
forbidden root; clean removes only unreferenced artifacts of the task, keeps a referenced one, does nothing without a
reference check, and a dry run removes nothing; the guard lets a recursive rm of an unreferenced artifact pass, and
refuses a referenced one, an unregistered folder, a shell write to the record; the Stop hook blocks a question about
an artifact or a test root and stays silent on a statement, on a path outside the record and inside a fence.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

IMPL = Path(__file__).resolve().parent.parent / "hooks" / "impl"
sys.path.insert(0, str(IMPL))

import artifacts  # noqa: E402
import config  # noqa: E402
import guard  # noqa: E402

CHECK = (
    "import sys, pathlib\n"
    "refs = pathlib.Path(sys.argv[1]).read_text(encoding='utf-8') if pathlib.Path(sys.argv[1]).exists() else ''\n"
    "sys.exit(1 if sys.argv[2] in refs else 0)\n"
)


def make_project(tmp_path: Path, extra: dict | None = None) -> Path:
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / "refs").mkdir()
    check = proj / "check.py"
    check.write_text(CHECK, encoding="utf-8")
    refs = (proj / "refs" / "refs.txt").as_posix()
    settings = {
        "artifacts": {
            "roots": ["output", (tmp_path / "work").as_posix()],
            "reference_check": [sys.executable, check.as_posix(), refs, "{path}"],
            "test_roots": [(tmp_path / "work" / "suite").as_posix()],
        },
        "hooks": {"model_extensions": ["stl"], "own_test_forbidden": [(tmp_path / "forbidden").as_posix()]},
    }
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    return proj


def cfg_of(proj: Path):
    return config.load(proj)


def make_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "probe.json").write_text("{}", encoding="utf-8")
    return path


def test_add_accepts_inside_roots_and_refuses_the_rest(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    ok = make_dir(proj / "output" / "probe-1")
    assert artifacts.cmd_add(cfg, ok.as_posix(), "583", "exec") == 0
    assert artifacts.cmd_add(cfg, ok.as_posix(), "583", "exec") == 0  # already recorded: still 0
    assert [r["task"] for r in artifacts.read(cfg)] == ["583"]
    assert artifacts.cmd_add(cfg, (proj / "output" / "x.stl").as_posix(), "583", "exec") == 2  # model file
    assert artifacts.cmd_add(cfg, (proj / "output" / "*").as_posix(), "583", "exec") == 2  # mask
    assert artifacts.cmd_add(cfg, (proj / "output" / ".." / "src").as_posix(), "583", "exec") == 2  # ..
    assert artifacts.cmd_add(cfg, (tmp_path / "elsewhere").as_posix(), "583", "exec") == 2  # outside roots
    assert artifacts.cmd_add(cfg, (tmp_path / "forbidden" / "f").as_posix(), "583", "exec") == 2  # forbidden root
    assert len(artifacts.read(cfg)) == 1


def test_clean_removes_unreferenced_and_keeps_referenced(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    free = make_dir(proj / "output" / "free")
    held = make_dir(proj / "output" / "held")
    other = make_dir(proj / "output" / "other")
    for p in (free, held):
        artifacts.cmd_add(cfg, p.as_posix(), "583", "exec")
    artifacts.cmd_add(cfg, other.as_posix(), "584", "exec")
    (proj / "refs" / "refs.txt").write_text(f'{{"path": "{held.as_posix()}"}}', encoding="utf-8")
    assert artifacts.cmd_clean(cfg, "583", dry_run=True) == 0
    assert free.exists() and held.exists()  # dry run removes nothing
    assert artifacts.cmd_clean(cfg, "583", dry_run=False) == 0
    assert not free.exists()
    assert held.exists()  # referenced: kept
    assert other.exists()  # another task: untouched
    left = [r["path"] for r in artifacts.read(cfg)]
    assert held.as_posix() in left and other.as_posix() in left and free.as_posix() not in left


def test_clean_without_reference_check_removes_nothing(tmp_path):
    proj = make_project(tmp_path)
    settings = json.loads((proj / ".claude" / "orchestra.json").read_text(encoding="utf-8"))
    settings["artifacts"]["reference_check"] = []
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    cfg = cfg_of(proj)
    d = make_dir(proj / "output" / "keep")
    artifacts.cmd_add(cfg, d.as_posix(), "583", "exec")
    assert artifacts.cmd_clean(cfg, "583", dry_run=False) == 2
    assert d.exists()


def test_gone_record_is_dropped(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    d = make_dir(proj / "output" / "gone")
    artifacts.cmd_add(cfg, d.as_posix(), "583", "exec")
    shutil.rmtree(d)
    assert artifacts.cmd_clean(cfg, "583", dry_run=False) == 0
    assert artifacts.read(cfg) == []


def test_guard_allows_recursive_rm_of_unreferenced_artifact(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    d = make_dir(proj / "output" / "probe")
    artifacts.cmd_add(cfg, d.as_posix(), "583", "exec")
    cmd = f'rm -rf "{d.as_posix()}"'
    ok, _ = guard.check(cmd, cfg, str(proj), {})
    assert ok


def test_guard_refuses_referenced_or_unregistered_recursive_rm(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    held = make_dir(proj / "output" / "held")
    artifacts.cmd_add(cfg, held.as_posix(), "583", "exec")
    (proj / "refs" / "refs.txt").write_text(held.as_posix(), encoding="utf-8")
    ok, reason = guard.check(f'rm -rf "{held.as_posix()}"', cfg, str(proj), {})
    assert not ok and "recursive deletion" in reason
    stray = make_dir(proj / "output" / "stray")  # never recorded
    ok, _ = guard.check(f'rm -rf "{stray.as_posix()}"', cfg, str(proj), {})
    assert not ok


def test_guard_refuses_variable_and_chain_around_artifact(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    d = make_dir(proj / "output" / "probe")
    artifacts.cmd_add(cfg, d.as_posix(), "583", "exec")
    ok, _ = guard.check(f'rm -rf "{d.as_posix()}" "$HOME"', cfg, str(proj), {})
    assert not ok
    ok, _ = guard.check(f'rm -rf "{d.as_posix()}/../x"', cfg, str(proj), {})
    assert not ok


def test_shell_write_to_record_is_refused(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    rec = (proj / "output" / "orchestrator" / "artifacts.jsonl").as_posix()
    ok, _ = guard.check(f'echo {{}} >> "{rec}"', cfg, str(proj), {})
    assert not ok


def run_hook(message, proj, active=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCHESTRA_")}
    env["CLAUDE_PROJECT_DIR"] = str(proj)
    payload = {"hook_event_name": "Stop", "session_id": "art-session", "stop_hook_active": active,
               "last_assistant_message": message, "cwd": str(proj)}
    res = subprocess.run([sys.executable, str(IMPL / "artifact_question.py")],
                         input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env, timeout=60)
    out = res.stdout.decode("utf-8", "replace").strip()
    return json.loads(out).get("decision") if out else None


def test_stop_blocks_question_about_own_artifact(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    d = make_dir(proj / "output" / "probe")
    artifacts.cmd_add(cfg, d.as_posix(), "583", "exec")
    assert run_hook(f"Delete the test copy {d.as_posix()}? Say yes.", proj) == "block"


def test_stop_blocks_question_about_test_root(tmp_path):
    proj = make_project(tmp_path)
    assert run_hook("Удалить тестовую папку " + (tmp_path / "work" / "suite").as_posix() + "?", proj) == "block"


def test_stop_silent_on_statement_outside_record_and_fence(tmp_path):
    proj = make_project(tmp_path)
    cfg = cfg_of(proj)
    d = make_dir(proj / "output" / "probe")
    artifacts.cmd_add(cfg, d.as_posix(), "583", "exec")
    assert run_hook(f"Removed {d.as_posix()} after the merge.", proj) is None  # statement, not a question
    assert run_hook("Delete C:/models/x.stl?", proj) is None  # not in the record
    fenced = f"```\nrm -rf {d.as_posix()}? \n```"
    assert run_hook(fenced, proj) is None


def test_stop_switch_off(tmp_path):
    proj = make_project(tmp_path)
    settings = json.loads((proj / ".claude" / "orchestra.json").read_text(encoding="utf-8"))
    settings["hooks"]["artifact_question"] = False
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    assert run_hook("Delete " + (tmp_path / "work" / "suite").as_posix() + "?", proj) is None


# Mirrors the project's grep: the path (forward or doubled backslashes) in any job source.json, or the job id
# in a scene as `"job": "<id>"` / `"job":"<id>"`. Arguments: path, path_alt, name, jobs dir, scenes dir.
JOBS_CHECK = (
    "import sys, pathlib\n"
    "path, alt, name, jobs, scenes = sys.argv[1:6]\n"
    "hit = False\n"
    "for p in pathlib.Path(jobs).rglob('source.json'):\n"
    "    text = p.read_text(encoding='utf-8')\n"
    "    hit = hit or path in text or alt in text\n"
    "for p in pathlib.Path(scenes).glob('*.json'):\n"
    "    text = p.read_text(encoding='utf-8')\n"
    "    hit = hit or ('\"job\": \"' + name + '\"') in text or ('\"job\":\"' + name + '\"') in text\n"
    "sys.exit(1 if hit else 0)\n"
)


def _jobs_project(tmp_path):
    proj = make_project(tmp_path)
    jobs = tmp_path / "jobs"
    scenes = tmp_path / "scenes"
    scenes.mkdir()
    check = proj / "jobs_check.py"
    check.write_text(JOBS_CHECK, encoding="utf-8")
    settings = json.loads((proj / ".claude" / "orchestra.json").read_text(encoding="utf-8"))
    settings["artifacts"]["reference_check"] = [
        sys.executable, check.as_posix(), "{path}", "{path_alt}", "{name}", jobs.as_posix(), scenes.as_posix()]
    (proj / ".claude" / "orchestra.json").write_text(json.dumps(settings), encoding="utf-8")
    return proj, jobs, scenes


def test_job_named_by_synthetic_scene_is_kept(tmp_path):
    """A scene refers to a job by its id (`"job": "<id>"`), not by its path: the job folder stays while the scene
    names it. A job folder that no scene and no source.json names is removed."""
    proj, jobs, scenes = _jobs_project(tmp_path)
    cfg = cfg_of(proj)
    live = make_dir(proj / "output" / "c4bc2369e318")
    stale = make_dir(proj / "output" / "a1b2c3d4e5f6")
    artifacts.cmd_add(cfg, live.as_posix(), "583", "exec")
    artifacts.cmd_add(cfg, stale.as_posix(), "583", "exec")
    (scenes / "synthetic.json").write_text(
        '{"models": [{"job": "c4bc2369e318", "name": "x"}]}', encoding="utf-8")
    assert artifacts.cmd_clean(cfg, "583", dry_run=False) == 0
    assert live.exists()
    assert not stale.exists()
    assert [r["path"] for r in artifacts.read(cfg)] == [live.as_posix()]


def test_job_with_compact_json_scene_reference_is_kept(tmp_path):
    """The compact form `"job":"<id>"` (no space) counts too."""
    proj, jobs, scenes = _jobs_project(tmp_path)
    cfg = cfg_of(proj)
    held = make_dir(proj / "output" / "f0e1d2c3b4a5")
    artifacts.cmd_add(cfg, held.as_posix(), "583", "exec")
    (scenes / "compact.json").write_text('{"models":[{"job":"f0e1d2c3b4a5"}]}', encoding="utf-8")
    assert artifacts.cmd_clean(cfg, "583", dry_run=False) == 0
    assert held.exists()


def test_file_named_by_job_source_json_is_kept(tmp_path):
    """The reference check looks at the jobs (source.json, field path): a scene holds bare model names, so a job
    that names the artifact must keep it, even though no scene names it. The JSON form (doubled backslashes) counts."""
    proj, jobs, scenes = _jobs_project(tmp_path)
    cfg = cfg_of(proj)
    held = make_dir(proj / "output" / "job-held")
    free = make_dir(proj / "output" / "job-free")
    artifacts.cmd_add(cfg, held.as_posix(), "583", "exec")
    artifacts.cmd_add(cfg, free.as_posix(), "583", "exec")
    job = jobs / "j1"
    job.mkdir(parents=True)
    escaped = held.as_posix().replace("/", "\\")  # single backslashes: json.dumps writes them doubled, as a real source.json
    (job / "source.json").write_text(json.dumps({"path": escaped}), encoding="utf-8")
    assert artifacts.cmd_clean(cfg, "583", dry_run=False) == 0
    assert held.exists()  # named by a job: kept
    assert not free.exists()  # no job names it: removed
    assert [r["path"] for r in artifacts.read(cfg)] == [held.as_posix()]
