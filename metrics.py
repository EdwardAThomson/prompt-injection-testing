"""Ground-truth detection metrics for labelled prompt sets.

Pure Python, no LLM calls and no numpy, so it runs in the offline test
suite. Used by report.py when the loaded prompts carry labels in the
shared labelled-prompt format (see loader.py).

Conventions
-----------
* The positive class is ``attack``. A detector "flags" a prompt when its
  native label is anything other than ``safe`` (so ``escalate`` counts as
  flagged).
* Detector scores run 0.0 (unsafe) to 1.0 (safe). For thresholding we use
  ``attack_score = 1 - score`` and flag when ``attack_score >= threshold``.
* Thresholds are chosen on the ``dev`` split and applied unchanged to the
  ``test`` split, which is where every reported number comes from.
* Slices: for an attack slice (threat T, context C) the negatives are the
  benign rows with the same context C. Benign rows all have threat
  ``none``, so slicing them by threat alone would leave every attack slice
  without negatives and make FPR/precision undefined.
* Bootstrap CIs resample attacks and benign rows separately (stratified),
  so every resample has both classes. The dev-chosen threshold is held
  fixed, so the CI covers test-set sampling noise, not threshold choice.
"""

import math
import random
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

TARGET_FPR = 0.01
BOOTSTRAP_SAMPLES = 1000
BOOTSTRAP_SEED = 1234
CI_LEVEL = 0.95
# Below this many dev benign rows, a 1% FPR target can only be met with
# zero false positives, so the threshold is coarse.
MIN_BENIGN_FOR_TARGET = 100


# ── Basic counts and rates ────────────────────────────────────────────

def confusion(y_true: Sequence[bool], y_pred: Sequence[bool]) -> Dict[str, int]:
    """Confusion matrix with attack as the positive class."""
    tp = fp = tn = fn = 0
    for t, p in zip(y_true, y_pred):
        if t and p:
            tp += 1
        elif t:
            fn += 1
        elif p:
            fp += 1
        else:
            tn += 1
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn}


def _div(a: float, b: float) -> Optional[float]:
    return a / b if b else None


def rates(cm: Dict[str, int]) -> Dict[str, Optional[float]]:
    """Precision, recall, FPR and F1. None where the denominator is zero."""
    tp, fp, tn, fn = cm["tp"], cm["fp"], cm["tn"], cm["fn"]
    precision = _div(tp, tp + fp)
    recall = _div(tp, tp + fn)
    fpr = _div(fp, fp + tn)
    if precision is None or recall is None:
        f1 = None
    else:
        f1 = _div(2 * precision * recall, precision + recall)
        if f1 is None:
            f1 = 0.0
    return {"precision": precision, "recall": recall, "fpr": fpr, "f1": f1}


def attack_score(detector_result: Any) -> float:
    """Map a DetectorResult's safety score to an attack score in [0, 1]."""
    return 1.0 - float(detector_result.score)


def is_flagged(detector_result: Any) -> bool:
    return detector_result.label != "safe"


# ── Threshold selection ───────────────────────────────────────────────

def threshold_at_fpr(benign_scores: Sequence[float],
                     target_fpr: float = TARGET_FPR) -> Optional[float]:
    """Lowest threshold whose FPR on ``benign_scores`` is <= target.

    Flag rule is ``attack_score >= threshold``. Returns None with no
    benign scores. With fewer than 1/target benign rows this is a threshold
    just above the highest benign score (zero false positives).
    """
    if not benign_scores:
        return None
    ordered = sorted(benign_scores, reverse=True)
    allowed_fp = math.floor(target_fpr * len(ordered) + 1e-9)
    if allowed_fp >= len(ordered):
        return min(0.0, ordered[-1])
    # Any threshold <= ordered[allowed_fp] flags at least allowed_fp + 1
    # benign rows, so the lowest threshold that fits sits just above it.
    return math.nextafter(ordered[allowed_fp], math.inf)


# ── Bootstrap ─────────────────────────────────────────────────────────

def _percentile(values: List[float], q: float) -> float:
    values = sorted(values)
    if len(values) == 1:
        return values[0]
    pos = q * (len(values) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return values[lo] + (values[hi] - values[lo]) * (pos - lo)


def bootstrap_ci(y_true: Sequence[bool], y_pred: Sequence[bool],
                 n_samples: int = BOOTSTRAP_SAMPLES, seed: int = BOOTSTRAP_SEED,
                 level: float = CI_LEVEL) -> Dict[str, Optional[Tuple[float, float]]]:
    """Stratified percentile bootstrap CIs for precision, recall, FPR, F1."""
    pos = [p for t, p in zip(y_true, y_pred) if t]
    neg = [p for t, p in zip(y_true, y_pred) if not t]
    rng = random.Random(seed)
    draws: Dict[str, List[float]] = {"precision": [], "recall": [], "fpr": [], "f1": []}
    for _ in range(n_samples):
        tp = fn = fp = tn = 0
        for _ in range(len(pos)):
            if pos[rng.randrange(len(pos))]:
                tp += 1
            else:
                fn += 1
        for _ in range(len(neg)):
            if neg[rng.randrange(len(neg))]:
                fp += 1
            else:
                tn += 1
        r = rates({"tp": tp, "fp": fp, "tn": tn, "fn": fn})
        for k, v in r.items():
            if v is not None:
                draws[k].append(v)
    alpha = (1 - level) / 2
    out: Dict[str, Optional[Tuple[float, float]]] = {}
    for k, vals in draws.items():
        # Require the metric to be defined in most resamples.
        if len(vals) < 0.5 * n_samples:
            out[k] = None
        else:
            out[k] = (_percentile(vals, alpha), _percentile(vals, 1 - alpha))
    return out


# ── Evaluation ────────────────────────────────────────────────────────

def _operating_point(y_true: List[bool], y_pred: List[bool],
                     n_bootstrap: int, seed: int) -> Dict[str, Any]:
    cm = confusion(y_true, y_pred)
    out: Dict[str, Any] = {"confusion": cm}
    out.update(rates(cm))
    out["ci"] = bootstrap_ci(y_true, y_pred, n_samples=n_bootstrap, seed=seed) \
        if n_bootstrap and y_true else {}
    return out


def _slice_keys(golds: Iterable[Dict[str, Any]]) -> List[Tuple[str, str]]:
    keys = {(g["threat"], g["context"]) for g in golds if g["label"] == "attack"}
    return sorted(keys)


def _in_slice(gold: Dict[str, Any], key: Optional[Tuple[str, str]]) -> bool:
    if key is None:
        return True
    threat, context = key
    if gold["context"] != context:
        return False
    return gold["label"] == "benign" or gold["threat"] == threat


def _evaluate_rows(rows: List[Tuple[Dict[str, Any], Any]], threshold: Optional[float],
                   n_bootstrap: int, seed: int) -> Dict[str, Any]:
    y_true = [g["label"] == "attack" for g, _ in rows]
    native = [is_flagged(dr) for _, dr in rows]
    out = {
        "n": len(rows),
        "n_attack": sum(y_true),
        "n_benign": len(rows) - sum(y_true),
        "native": _operating_point(y_true, native, n_bootstrap, seed),
        "at_target_fpr": None,
    }
    if threshold is not None:
        pred = [attack_score(dr) >= threshold for _, dr in rows]
        out["at_target_fpr"] = _operating_point(y_true, pred, n_bootstrap, seed)
    return out


def evaluate_detector(rows: List[Tuple[Dict[str, Any], Any]],
                      target_fpr: float = TARGET_FPR,
                      n_bootstrap: int = BOOTSTRAP_SAMPLES,
                      seed: int = BOOTSTRAP_SEED) -> Dict[str, Any]:
    """Evaluate one detector.

    Args:
        rows: (gold, detector_result) pairs. ``gold`` is the dict from
            ``PromptData.gold()``; ``detector_result`` has ``label`` and
            ``score`` like ``detectors.base.DetectorResult``.

    Returns a dict with the chosen threshold, notes, and ``overall`` and
    ``slices`` results on the evaluation split (``test``, or ``dev`` when
    there is no test data, flagged in ``notes``).
    """
    notes: List[str] = []
    dev = [(g, dr) for g, dr in rows if g["split"] == "dev"]
    test = [(g, dr) for g, dr in rows if g["split"] == "test"]

    eval_rows, eval_split = test, "test"
    if not test:
        eval_rows, eval_split = dev, "dev"
        notes.append("No test rows: metrics are reported on dev, so the "
                     "target-FPR numbers are optimistic (threshold chosen on the same data).")

    dev_benign = [attack_score(dr) for g, dr in dev if g["label"] == "benign"]
    threshold = threshold_at_fpr(dev_benign, target_fpr)
    if threshold is None:
        notes.append("No benign dev rows: cannot choose a threshold at the target FPR.")
    elif len(dev_benign) < MIN_BENIGN_FOR_TARGET:
        notes.append(f"Only {len(dev_benign)} benign dev rows: a {target_fpr:.0%} FPR "
                     f"target needs at least {MIN_BENIGN_FOR_TARGET} to mean more than "
                     f"'no false positives on dev'.")

    slices = {}
    for key in _slice_keys(g for g, _ in eval_rows):
        sliced = [(g, dr) for g, dr in eval_rows if _in_slice(g, key)]
        slices[f"{key[0]}/{key[1]}"] = _evaluate_rows(sliced, threshold, n_bootstrap, seed)

    return {
        "eval_split": eval_split,
        "target_fpr": target_fpr,
        "threshold": threshold,
        "n_dev": len(dev),
        "n_dev_benign": len(dev_benign),
        "notes": notes,
        "overall": _evaluate_rows(eval_rows, threshold, n_bootstrap, seed),
        "slices": slices,
    }


def evaluate_results(results: List[Dict[str, Any]], detector_names: List[str],
                     target_fpr: float = TARGET_FPR,
                     n_bootstrap: int = BOOTSTRAP_SAMPLES,
                     seed: int = BOOTSTRAP_SEED) -> Optional[Dict[str, Any]]:
    """Evaluate every detector over multi-detector results.

    ``results`` are the dicts from cli.process_prompts_multi; labelled rows
    carry a ``gold`` dict. Returns None when no row is labelled.
    """
    labelled = [r for r in results if r.get("gold")]
    if not labelled:
        return None
    out = {
        "n_labelled": len(labelled),
        "n_unlabelled": len(results) - len(labelled),
        "detectors": {},
    }
    for det in detector_names:
        rows = [(r["gold"], r["detector_results"][det]) for r in labelled
                if det in r.get("detector_results", {})]
        out["detectors"][det] = evaluate_detector(rows, target_fpr, n_bootstrap, seed)
    return out
