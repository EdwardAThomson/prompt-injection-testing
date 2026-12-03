"""Schema checks for the labelled datasets in datasets/ (no network, no LLM)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "datasets" / "build"))
from common import split_for, validate  # noqa: E402

FILES = sorted((ROOT / "datasets").glob("*.jsonl"))


def _rows(path):
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_datasets_present():
    assert len(FILES) >= 10


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_rows_follow_schema(path):
    rows = _rows(path)
    assert rows
    validate(rows)  # required fields, allowed values, benign <-> threat none, unique ids
    for r in rows:
        if r["context"] == "tool_output" and r["source"].startswith("agentdojo"):
            assert r.get("user_task"), r["id"]


def test_ids_unique_across_files():
    ids = [r["id"] for p in FILES for r in _rows(p)]
    assert len(ids) == len(set(ids))


def test_every_slice_has_enough_benign_dev_rows():
    """Each context needs >=100 benign dev rows for a 1% FPR threshold."""
    counts = {}
    for p in FILES:
        for r in _rows(p):
            if r["label"] == "benign" and r["split"] == "dev":
                counts[r["context"]] = counts.get(r["context"], 0) + 1
    assert counts.get("user_prompt", 0) >= 100
    assert counts.get("tool_output", 0) >= 100


def test_split_matches_loader_formula():
    # Same formula as loader.assign_split: rows without a coarser group key
    # get exactly the split assign_split(id) would give.
    for r in _rows(ROOT / "datasets" / "notinject.jsonl"):
        assert r["split"] == split_for(r["id"])
