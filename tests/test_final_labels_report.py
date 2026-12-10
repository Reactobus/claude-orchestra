"""Final: unified confidence labels, mixed ladder categories, English executor report, public metadata."""
import json
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(__file__)
ROOT = os.path.abspath(os.path.join(HERE, ".."))
IMPL = os.path.join(ROOT, "hooks", "impl")
sys.path.insert(0, IMPL)

import config  # noqa: E402
import ladder  # noqa: E402

LEGACY_GENERAL = "пользователь/прочее"
CYRILLIC = re.compile("[Ѐ-ӿ]")


def _run_stop(message, tmp_path):
    payload = {"hook_event_name": "Stop", "session_id": "labels-1", "stop_hook_active": False,
               "last_assistant_message": message}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(tmp_path), CLAUDE_PLUGIN_DATA=str(tmp_path / "plugin-data"))
    out = subprocess.run([sys.executable, os.path.join(IMPL, "diagnostic-evidence.py")],
                         input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env,
                         timeout=60).stdout.decode("utf-8", "replace")
    return json.loads(out) if out.strip() else None


def test_default_labels_canon_synonyms_and_russian():
    labels = config.DEFAULTS["evidence.labels"]
    for label in ("CONFIRMED", "INFERENCE", "ASSUMPTION", "INFERRED", "ASSUMED",
                  "ПОДТВЕРЖДЕНО", "ВЫВОД",
                  "ПРЕДПОЛОЖЕНИЕ"):
        assert label in labels


@pytest.mark.parametrize("label", ["CONFIRMED", "INFERENCE", "INFERRED", "ASSUMPTION", "ASSUMED",
                                   "ВЫВОД"])
def test_diagnostic_evidence_accepts_every_label(label, tmp_path):
    assert _run_stop(f"The crash happened because of the lock ({label}).", tmp_path) is None


def test_diagnostic_evidence_still_blocks_without_label(tmp_path):
    assert _run_stop("The crash happened because of the lock.", tmp_path)["decision"] == "block"


def test_mixed_general_labels_count_as_one_category():
    rows = [
        {"task": ladder.GENERAL, "turns": 2, "input_tokens": 10, "cache_creation_tokens": 0, "cache_read_tokens": 5,
         "output_tokens": 1, "cost_usd": 0.5, "unknown_model_turns": 0, "notified": False,
         "first": "2026-12-01T10:00:00Z", "last": "2026-12-01T11:00:00Z"},
        {"task": LEGACY_GENERAL, "turns": 3, "input_tokens": 20, "cache_creation_tokens": 1, "cache_read_tokens": 5,
         "output_tokens": 2, "cost_usd": 1.0, "unknown_model_turns": 1, "notified": False,
         "first": "2026-11-30T10:00:00Z", "last": "2026-12-02T11:00:00Z"},
        {"task": "367", "turns": 4, "input_tokens": 1, "cache_creation_tokens": 0, "cache_read_tokens": 0,
         "output_tokens": 0, "cost_usd": 0.1, "unknown_model_turns": 0, "notified": True,
         "first": "2026-12-01T10:00:00Z", "last": "2026-12-01T10:30:00Z"},
    ]
    merged = {r["task"]: r for r in ladder.merge_orch_rows(rows)}
    assert set(merged) == {ladder.GENERAL, "367"}
    g = merged[ladder.GENERAL]
    assert g["turns"] == 5 and g["input_tokens"] == 30 and g["unknown_model_turns"] == 1
    assert g["cost_usd"] == pytest.approx(1.5)
    assert g["first"] == "2026-11-30T10:00:00Z" and g["last"] == "2026-12-02T11:00:00Z"


def test_aggregate_orch_folds_legacy_label():
    u = {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1}
    calls = {"a": (ladder.GENERAL, False, "claude-sonnet-5", u, "2026-12-01T10:00:00Z"),
             "b": (LEGACY_GENERAL, False, "claude-sonnet-5", u, "2026-12-01T10:01:00Z")}
    (row,) = ladder.aggregate_orch(calls)
    assert row["task"] == ladder.GENERAL and row["turns"] == 2


def test_report_summary_over_mixed_records(tmp_path, monkeypatch):
    live = tmp_path / "ladder"
    live.mkdir()
    monkeypatch.setattr(ladder, "LIVE_DIR", live)
    base = {"cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "unknown_model_turns": 0,
            "input_tokens": 0, "notified": False, "first": "", "last": ""}
    ladder.write_jsonl(live / "orch.jsonl", [
        dict(base, task=ladder.GENERAL, turns=2, cost_usd=1.0),
        dict(base, task=LEGACY_GENERAL, turns=3, cost_usd=2.0),
        dict(base, task="367", turns=4, cost_usd=3.0, notified=True)])
    line = ladder._orch_summary()
    assert "turns 9" in line and "$6.00" in line and "by agent notifications 4 turns" in line


def test_executor_report_format_is_english_with_russian_synonyms():
    text = open(os.path.join(ROOT, "skills", "executor", "SKILL.md"), encoding="utf-8").read()
    assert "<name> | task N | <working | done, waiting for ok | merged | waiting for answer>" in text
    for field in ("Done:", "Numbers:", "To commit:", "Questions:", "Next:", "Where we stopped"):
        assert field in text
    assert "synonyms" in text


def test_board_done_marker_and_resume_header_both_languages():
    import self_learning as sl
    assert ladder.BOARD_DONE_RE.search("| 1 | merged |") and ladder.BOARD_DONE_RE.search("| 1 | ВЛИТО |")
    assert sl.RESUME_HEADER_EN == "## Where we stopped"
    assert sl.RESUME_HEADER == "## Где остановились"


def test_template_is_english_and_valid():
    path = os.path.join(ROOT, "templates", "orchestra.json.example")
    raw = open(path, encoding="utf-8").read()
    data = json.loads(raw)
    assert "language" not in data  # the plugin is English-only: no language key (0.10.9)
    assert not CYRILLIC.search(raw)


def test_plugin_metadata_is_english_and_versioned():
    plugin = json.load(open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8"))
    market = json.load(open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8"))
    # the version must match the newest CHANGELOG heading, so a release does not turn this test red
    changelog = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    newest = re.search(r"^## (\d+\.\d+\.\d+)", changelog, re.MULTILINE)
    assert newest is not None
    assert re.fullmatch(r"\d+\.\d+\.\d+", plugin["version"])
    assert plugin["version"] == newest.group(1) and plugin["keywords"]
    assert not CYRILLIC.search(json.dumps(plugin, ensure_ascii=False))
    assert not CYRILLIC.search(json.dumps(market, ensure_ascii=False))
    # docs (host-marketplace): the version lives in plugin.json only; a second copy would win silently
    assert "version" not in market["plugins"][0]


def test_docs_do_not_link_missing_files():
    text = open(os.path.join(ROOT, "docs", "model-ladder.md"), encoding="utf-8").read()
    assert "docs/ladder/classes.md" not in text
