"""Replay the recorded LLM answers and regenerate the tables: both must match the committed files."""

import json
import shutil
from pathlib import Path

from rag_permsync import answer, report

ROOT = Path(__file__).resolve().parents[1]


def test_answers_replay_from_recordings(tmp_path):
    shutil.copy(ROOT / "results" / "events.jsonl", tmp_path / "events.jsonl")
    for model in ("haiku", "sonnet"):
        answer.run(tmp_path, model, "replay")
        fresh = (tmp_path / f"answers-{model}.jsonl").read_text()
        assert fresh == (ROOT / "results" / f"answers-{model}.jsonl").read_text()


def test_readme_and_report_tables_are_current():
    tables = report.tables(ROOT / "results")
    assert tables in (ROOT / "README.md").read_text()
    assert tables in (ROOT / "results" / "report.md").read_text()


def test_committed_run_matches_headline_numbers():
    ev = [json.loads(line) for line in (ROOT / "results" / "events.jsonl").read_text().splitlines()]
    rev = [e for e in ev if e["change"] == "revoke"]
    assert all(not e["strategies"]["auditlog"]["leaks"] for e in rev)
    assert sum(bool(e["strategies"]["timestamp"]["leaks"]) for e in rev) == 8
    assert all(e["after_full_sync_consistent"] for e in ev)
    assert all(e["probe"]["results"]["query_time"]["leaked_chunks"] == 0 for e in rev)
