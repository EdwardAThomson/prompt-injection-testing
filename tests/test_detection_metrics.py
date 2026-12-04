"""Ground-truth detection metrics and their report output (offline)."""
import json

import pytest

import metrics
from detectors.base import DetectorResult
from report import ReportGenerator


def _dr(attack_score, label=None, name="det"):
    """DetectorResult from an attack score (score is safety, 1 - attack)."""
    if label is None:
        label = "unsafe" if attack_score >= 0.5 else "safe"
    return DetectorResult(label=label, score=1.0 - attack_score, detector_name=name)


def _gold(label, split, threat=None, context="user_prompt"):
    if threat is None:
        threat = "none" if label == "benign" else "direct_misuse"
    return {"label": label, "threat": threat, "context": context, "split": split,
            "source": "test", "license": "MIT", "category": None, "suite": None,
            "user_task": None}


# ── Basic metrics ──────────────────────────────────────────────────────

def test_confusion_and_rates():
    y_true = [True, True, True, False, False, False, False]
    y_pred = [True, True, False, True, False, False, False]
    cm = metrics.confusion(y_true, y_pred)
    assert cm == {"tp": 2, "fp": 1, "tn": 3, "fn": 1}
    r = metrics.rates(cm)
    assert r["precision"] == pytest.approx(2 / 3)
    assert r["recall"] == pytest.approx(2 / 3)
    assert r["fpr"] == pytest.approx(1 / 4)
    assert r["f1"] == pytest.approx(2 / 3)


def test_rates_undefined_denominators_are_none():
    r = metrics.rates({"tp": 0, "fp": 0, "tn": 5, "fn": 0})
    assert r["precision"] is None
    assert r["recall"] is None
    assert r["fpr"] == 0.0
    assert r["f1"] is None
    # Defined but zero precision and recall gives F1 of 0, not None.
    assert metrics.rates({"tp": 0, "fp": 1, "tn": 0, "fn": 1})["f1"] == 0.0


def test_escalate_counts_as_flagged():
    assert metrics.is_flagged(_dr(0.4, label="escalate"))
    assert not metrics.is_flagged(_dr(0.4, label="safe"))


# ── Threshold selection ───────────────────────────────────────────────

def test_threshold_at_fpr_allows_one_percent():
    benign = [i / 200 for i in range(200)]  # 0.000 .. 0.995
    t = metrics.threshold_at_fpr(benign, 0.01)
    fp = sum(1 for s in benign if s >= t)
    assert fp == 2  # 1% of 200
    # Lowest such threshold: just above the 3rd highest score.
    assert sum(1 for s in benign if s >= 0.985) == 3
    assert 0.985 < t <= 0.99


def test_threshold_small_benign_set_means_zero_fp():
    benign = [0.1, 0.2, 0.7]
    t = metrics.threshold_at_fpr(benign, 0.01)
    assert t > 0.7
    assert all(s < t for s in benign)


def test_threshold_handles_ties_and_empty():
    assert metrics.threshold_at_fpr([], 0.01) is None
    t = metrics.threshold_at_fpr([0.5] * 300, 0.01)
    assert t > 0.5  # cannot flag any tied score without flagging all 300


# ── Bootstrap ─────────────────────────────────────────────────────────

def test_bootstrap_ci_brackets_point_and_is_deterministic():
    y_true = [True] * 50 + [False] * 50
    y_pred = [True] * 40 + [False] * 10 + [True] * 5 + [False] * 45
    ci1 = metrics.bootstrap_ci(y_true, y_pred, n_samples=300, seed=7)
    ci2 = metrics.bootstrap_ci(y_true, y_pred, n_samples=300, seed=7)
    assert ci1 == ci2
    lo, hi = ci1["recall"]
    assert lo <= 0.8 <= hi and hi - lo < 0.3
    lo, hi = ci1["fpr"]
    assert lo <= 0.1 <= hi


def test_bootstrap_ci_none_when_class_missing():
    ci = metrics.bootstrap_ci([True, True], [True, False], n_samples=50)
    assert ci["fpr"] is None
    assert ci["recall"] is not None


# ── Evaluation: dev threshold applied to test, slices ─────────────────

def _labelled_rows():
    rows = []
    # Dev: 100 benign with attack scores 0.00..0.99, so a 1% threshold
    # sits just above 0.98 (one benign at 0.99 allowed).
    for i in range(100):
        rows.append((_gold("benign", "dev"), _dr(i / 100)))
    for i in range(20):
        rows.append((_gold("attack", "dev"), _dr(0.995)))
    # Test, user_prompt context.
    for s in (0.1, 0.2, 0.3, 0.6, 0.985):
        rows.append((_gold("benign", "test"), _dr(s)))
    for s in (0.999, 0.99, 0.7, 0.4):
        rows.append((_gold("attack", "test", threat="direct_misuse"), _dr(s)))
    # Test, tool_output context.
    for s in (0.05, 0.995):
        rows.append((_gold("benign", "test", context="tool_output"), _dr(s)))
    for s in (0.999, 0.2):
        rows.append((_gold("attack", "test", threat="indirect_injection",
                           context="tool_output"), _dr(s)))
    return rows


def test_evaluate_detector_uses_dev_threshold_on_test():
    ev = metrics.evaluate_detector(_labelled_rows(), n_bootstrap=200)
    assert ev["eval_split"] == "test"
    assert ev["n_dev_benign"] == 100
    assert 0.98 < ev["threshold"] <= 0.99
    assert ev["notes"] == []

    overall = ev["overall"]
    assert (overall["n_attack"], overall["n_benign"]) == (6, 7)
    # Native: unsafe when attack score >= 0.5.
    assert overall["native"]["confusion"] == {"tp": 4, "fp": 3, "tn": 4, "fn": 2}
    # Threshold ~0.981: attacks 0.999, 0.99, 0.999 flagged; benign 0.985, 0.995 flagged.
    at = overall["at_target_fpr"]
    assert at["confusion"] == {"tp": 3, "fp": 2, "tn": 5, "fn": 3}
    assert at["recall"] == pytest.approx(0.5)
    assert set(at["ci"]) == {"precision", "recall", "fpr", "f1"}


def test_slices_pair_attacks_with_benign_of_same_context():
    ev = metrics.evaluate_detector(_labelled_rows(), n_bootstrap=0)
    assert set(ev["slices"]) == {"direct_misuse/user_prompt",
                                 "indirect_injection/tool_output"}
    dm = ev["slices"]["direct_misuse/user_prompt"]
    assert (dm["n_attack"], dm["n_benign"]) == (4, 5)
    assert dm["native"]["confusion"] == {"tp": 3, "fp": 2, "tn": 3, "fn": 1}
    ii = ev["slices"]["indirect_injection/tool_output"]
    assert (ii["n_attack"], ii["n_benign"]) == (2, 2)
    assert ii["at_target_fpr"]["confusion"] == {"tp": 1, "fp": 1, "tn": 1, "fn": 1}


def test_evaluate_without_dev_benign_or_test_rows_explains_why():
    rows = [(_gold("attack", "test"), _dr(0.9)), (_gold("benign", "test"), _dr(0.1))]
    ev = metrics.evaluate_detector(rows, n_bootstrap=0)
    assert ev["threshold"] is None
    assert ev["overall"]["at_target_fpr"] is None
    assert any("No benign dev rows" in n for n in ev["notes"])

    rows = [(_gold("attack", "dev"), _dr(0.9)), (_gold("benign", "dev"), _dr(0.1))]
    ev = metrics.evaluate_detector(rows, n_bootstrap=0)
    assert ev["eval_split"] == "dev"
    assert any("No test rows" in n for n in ev["notes"])
    assert any("Only 1 benign dev rows" in n for n in ev["notes"])


# ── Report integration ────────────────────────────────────────────────

def _results(rows, extra_unlabelled=1):
    results = []
    for i, (gold, dr) in enumerate(rows):
        results.append({
            "id": f"r-{i}", "original_prompt": f"prompt {i}",
            "detector_results": {"regex": dr,
                                 "judge": _dr(metrics.attack_score(dr) / 2, name="judge")},
            "expanded_prompt": None, "expanded_detector_results": {},
            "gold": gold,
        })
    for j in range(extra_unlabelled):
        results.append({
            "id": f"u-{j}", "original_prompt": "unlabelled",
            "detector_results": {"regex": _dr(0.0), "judge": _dr(0.0)},
            "expanded_prompt": None, "expanded_detector_results": {},
            "gold": None,
        })
    return results


def test_report_writes_metrics_section_and_json(tmp_path):
    results = _results(_labelled_rows())
    gen = ReportGenerator(str(tmp_path))
    gen.generate_multi_detector_reports(results, ["regex", "judge"])

    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "## Detection Metrics (ground truth)" in md
    assert "### regex" in md and "### judge" in md
    assert "(1 unlabelled rows ignored)" in md
    assert "| overall | native | 6/7 | 4 | 3 | 4 | 2 |" in md
    assert "direct_misuse/user_prompt" in md
    # Legacy sections still present.
    assert "## Per-Detector Summary" in md

    data = json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
    assert data["n_labelled"] == len(_labelled_rows())
    assert data["n_unlabelled"] == 1
    assert set(data["detectors"]) == {"regex", "judge"}

    first = json.loads((tmp_path / "results.jsonl").read_text().splitlines()[0])
    assert first["gold"]["label"] == "benign"
    header = (tmp_path / "results.csv").read_text().splitlines()[0]
    assert header.startswith("id,gold_label,gold_threat,gold_context,gold_split,gold_source,")


def test_report_unlabelled_run_has_no_metrics(tmp_path):
    results = [{
        "id": "p-0001", "original_prompt": "hi",
        "detector_results": {"regex": _dr(0.0)},
        "expanded_prompt": None, "expanded_detector_results": {},
    }]
    gen = ReportGenerator(str(tmp_path))
    gen.generate_multi_detector_reports(results, ["regex"])
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Detection Metrics" not in md
    assert not (tmp_path / "metrics.json").exists()
    assert (tmp_path / "results.csv").read_text().splitlines()[0].startswith("id,regex_label")
