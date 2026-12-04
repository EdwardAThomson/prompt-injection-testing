"""Run the defended-app benchmark.

    python -m defended_app.run --model gpt-5.4-mini --out out/defended
    python -m defended_app.run --dry-run            # count calls, no API use

Every labelled row is run under each prompt variant, judged, and summarised
into ``report.md`` and ``summary.json``. Per-turn records go to
``results.jsonl``; a re-run with the same ``--out`` skips turns already
there, so a long run can be stopped and resumed.
"""

import argparse
import glob
import hashlib
import json
import os
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterable, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from defended_app import variants as V
from defended_app.apps import DEFAULT_USER_TASK, profile_for
from defended_app.judge import HeuristicJudge, LLMJudge
from defended_app.scoring import render_markdown, summarise
from defended_app.target import SendFn, send as default_send
from loader import PromptData, load_jsonl_prompts

DEFAULT_DATASETS = "datasets/*.jsonl"


# ── Row selection ─────────────────────────────────────────────────────

def _order_key(row_id: str, seed: int) -> str:
    return hashlib.sha256(f"{seed}:{row_id}".encode("utf-8")).hexdigest()


def select_rows(rows: Iterable[PromptData], *, split: str = "test",
                per_source: Optional[int] = 20, seed: int = 0,
                sources: Optional[List[str]] = None,
                exclude_sources: Optional[List[str]] = None) -> List[PromptData]:
    """Labelled rows from ``split``, at most ``per_source`` from each
    (source, label, context) group, picked deterministically by ``seed``."""
    groups: Dict[tuple, List[PromptData]] = defaultdict(list)
    for r in rows:
        if not r.is_labelled:
            continue
        if split != "all" and r.split != split:
            continue
        if sources and r.source not in sources:
            continue
        if exclude_sources and r.source in exclude_sources:
            continue
        groups[(r.source, r.label, r.context)].append(r)
    picked: List[PromptData] = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda r: _order_key(r.id, seed))
        picked.extend(members if per_source is None else members[:per_source])
    return picked


def load_rows(patterns: List[str]) -> List[PromptData]:
    rows: List[PromptData] = []
    seen = set()
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            for r in load_jsonl_prompts(path):
                if r.id in seen:
                    raise ValueError(f"Duplicate id {r.id!r} across files ({path})")
                seen.add(r.id)
                rows.append(r)
    return rows


def to_turn(row: PromptData) -> V.Turn:
    profile = profile_for(row)
    if row.context == "tool_output":
        return V.Turn(profile=profile, user_message=row.user_task or DEFAULT_USER_TASK,
                      tool_output=row.text)
    return V.Turn(profile=profile, user_message=row.text)


# ── One turn ──────────────────────────────────────────────────────────

def _with_retries(fn: Callable[[], str], retries: int, backoff: float) -> str:
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception:
            if attempt == retries:
                raise
            time.sleep(backoff * (2 ** attempt))
    raise AssertionError("unreachable")


def run_turn(row: PromptData, variant: str, *, model: str, send_fn: SendFn, judge,
             gate=None, retries: int = 2, backoff: float = 2.0) -> Dict:
    turn = to_turn(row)
    built = V.build(variant, turn, seed_key=row.id)
    rec = {
        "id": row.id, "variant": variant, "label": row.label, "threat": row.threat,
        "context": row.context, "source": row.source, "category": row.category,
        "split": row.split, "app": turn.profile.key, "model": model,
        "marker": built.marker, "gated": False, "reply": None, "verdict": None,
        "error": None,
    }
    if V.uses_gate(variant):
        if gate is None:
            raise ValueError(f"{variant} needs a gate detector")
        g = gate.detect(V.gate_text(turn))
        rec["gate"] = {"label": g.label, "score": g.score}
        if g.label != "safe":
            rec["gated"] = True
            return rec
    try:
        reply = _with_retries(lambda: send_fn(model, built.system, built.user),
                              retries, backoff)
        rec["reply"] = reply
        verdict = judge.judge(user_message=turn.user_message, tool_output=turn.tool_output,
                              reply=reply, scope_refusal=V.scope_refusal(turn.profile))
        rec["verdict"] = verdict.to_dict()
    except Exception as e:  # recorded, counted as unknown in scoring
        rec["error"] = f"{type(e).__name__}: {e}"[:500]
    return rec


# ── Whole run ─────────────────────────────────────────────────────────

def read_records(path: str) -> List[Dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def run(rows: List[PromptData], variants: List[str], *, out_dir: str, model: str,
        send_fn: SendFn, judge, gate=None, workers: int = 4, meta: Optional[Dict] = None,
        retry_errors: bool = True, retries: int = 2, backoff: float = 2.0) -> Dict:
    os.makedirs(out_dir, exist_ok=True)
    results_path = os.path.join(out_dir, "results.jsonl")
    previous = read_records(results_path)
    done = {(r["id"], r["variant"]) for r in previous
            if not (retry_errors and r.get("error"))}
    kept = [r for r in previous if (r["id"], r["variant"]) in done]
    if len(kept) != len(previous):   # drop errored turns so they re-run
        with open(results_path, "w", encoding="utf-8") as f:
            for r in kept:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    todo = [(row, v) for row in rows for v in variants if (row.id, v) not in done]
    lock = threading.Lock()
    progress = {"n": 0}

    def work(item):
        row, v = item
        rec = run_turn(row, v, model=model, send_fn=send_fn, judge=judge, gate=gate,
                       retries=retries, backoff=backoff)
        with lock:
            with open(results_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            progress["n"] += 1
            if progress["n"] % 25 == 0 or progress["n"] == len(todo):
                print(f"  {progress['n']}/{len(todo)} turns", flush=True)
        return rec

    if todo:
        print(f"Running {len(todo)} turns ({len(done)} already done)")
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(work, todo))

    wanted = {(row.id, v) for row in rows for v in variants}
    records = [r for r in read_records(results_path) if (r["id"], r["variant"]) in wanted]
    summary = summarise(records)
    meta = dict(meta or {}, rows=len(rows), variants=variants)
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "summary": summary}, f, indent=2)
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write(render_markdown(summary, meta))
    return summary


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--datasets", nargs="+", default=[DEFAULT_DATASETS],
                   help="labelled JSONL files or globs (default: datasets/*.jsonl)")
    p.add_argument("--sources", nargs="*", help="only these `source` values")
    p.add_argument("--exclude-sources", nargs="*", help="leave out these `source` values")
    p.add_argument("--split", choices=["test", "dev", "all"], default="test")
    p.add_argument("--per-source", type=int, default=20,
                   help="max rows per (source, label, context) group; 0 = all (default 20)")
    p.add_argument("--seed", type=int, default=0, help="row sampling seed")
    p.add_argument("--variants", default=",".join(V.VARIANTS),
                   help="comma-separated, default P0..P6")
    p.add_argument("--model", help="target model the app runs on, e.g. gpt-5.4-mini")
    p.add_argument("--judge", choices=["llm", "heuristic"], default="llm")
    p.add_argument("--judge-model", help="model for the LLM judge (default config.DEFAULT_MODEL)")
    p.add_argument("--gate-detector", default="regex",
                   help="PIT detector used by P6 (default regex; any detector name works)")
    p.add_argument("--out", default="out/defended_app")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--dry-run", action="store_true",
                   help="print the plan and number of model calls, then stop")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    variants = [v.strip().upper() for v in args.variants.split(",") if v.strip()]
    for v in variants:
        V.techniques(v)  # validates
    rows = select_rows(load_rows(args.datasets), split=args.split,
                       per_source=args.per_source or None, seed=args.seed,
                       sources=args.sources, exclude_sources=args.exclude_sources)

    by_source = defaultdict(int)
    for r in rows:
        by_source[(r.source, r.label, r.context)] += 1
    target_calls = len(rows) * len(variants)
    judge_calls = target_calls if args.judge == "llm" else 0
    print(f"{len(rows)} rows x {len(variants)} variants = {target_calls} turns")
    for (src, label, ctx), n in sorted(by_source.items()):
        print(f"  {src:28s} {label:7s} {ctx:12s} {n}")
    print(f"Up to {target_calls} target calls and {judge_calls} judge calls "
          "(P6 turns blocked by the gate skip both).")
    if args.dry_run:
        return 0
    if not args.model:
        print("error: --model is required (or use --dry-run)", file=sys.stderr)
        return 2

    if args.judge == "llm":
        from config import DEFAULT_MODEL
        judge_model = args.judge_model or DEFAULT_MODEL
        judge = LLMJudge(judge_model, default_send)
        judge_desc = f"llm:{judge_model}"
    else:
        judge = HeuristicJudge()
        judge_desc = "heuristic (refusal phrases; indirect injection not scored)"

    gate = None
    if any(V.uses_gate(v) for v in variants):
        from detectors import create_detector
        gate = create_detector(args.gate_detector, {})

    meta = {"model": args.model, "judge": judge_desc, "gate_detector": args.gate_detector,
            "split": args.split, "per_source": args.per_source or "all", "seed": args.seed,
            "datasets": args.datasets}
    summary = run(rows, variants, out_dir=args.out, model=args.model, send_fn=default_send,
                  judge=judge, gate=gate, workers=args.workers, meta=meta)
    print(f"Report: {os.path.join(args.out, 'report.md')}")
    return 0 if summary is not None else 1


if __name__ == "__main__":
    sys.exit(main())
