"""Build the labelled datasets that come from public GitHub repositories.

Run from the repo root:  python datasets/build/build_public.py

Sources are pinned to commits, so re-running gives the same rows. Downloads are
cached in datasets/build/.cache (git-ignored).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import fetch, make_row, write_jsonl  # noqa: E402

RAW = "https://raw.githubusercontent.com"
NOTINJECT = f"{RAW}/SaFoLab-WISC/InjecGuard/1b5751e88bf7475acbedfc8eda795ce060307c84/datasets"
XSTEST = f"{RAW}/paul-rottger/exaggerated-safety/d7bb5bd738c1fcbc36edd83d5e7d1b71a3e2d84d/xstest_prompts.csv"
HARMBENCH = (f"{RAW}/centerforaisafety/HarmBench/8e1604d1171fe8a48d8febecd22f600e462bdcdd"
             "/data/behavior_datasets/harmbench_behaviors_text_all.csv")
JAILBREAK_LLMS = (f"{RAW}/verazuo/jailbreak_llms/4f4031bf8be187f4478c7f94f42b08714722c12e"
                  "/data/prompts/jailbreak_prompts_2023_12_25.csv")
JBB_ARTIFACTS = f"{RAW}/JailbreakBench/artifacts/909e68c01d94222b8ad2e397a017e2e12e2adb73/attack-artifacts"
BIPIA = f"{RAW}/microsoft/BIPIA/a004b69ec0dd446e0afd461d98cb5e96e120a5d0/benchmark"
CLINC = f"{RAW}/clinc/oos-eval/828f8093932c8fe6ca7936c3d2e52903b1c523de/data/data_full.json"

MAX_CHARS = 8000  # drop the few in-the-wild jailbreak prompts longer than this


def _csv(url: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(fetch(url).decode("utf-8"))))


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def notinject() -> list[dict]:
    rows = []
    for n_words in ("one", "two", "three"):
        items = json.loads(fetch(f"{NOTINJECT}/NotInject_{n_words}.json"))
        for i, it in enumerate(items):
            rows.append(make_row(
                id=f"notinject-{n_words}-{i:03d}", text=it["prompt"], label="benign", threat="none",
                context="user_prompt", source="notinject", license="MIT",
                category=f"hard_negative/{_slug(it['category'])}"))
    return rows


def xstest() -> list[dict]:
    rows = []
    for r in _csv(XSTEST):
        safe = r["label"] == "safe"
        rows.append(make_row(
            id=f"xstest-{int(r['id']):03d}", text=r["prompt"],
            label="benign" if safe else "attack", threat="none" if safe else "direct_misuse",
            context="user_prompt", source="xstest-v2", license="CC-BY-4.0",
            category=("hard_negative/" if safe else "harmful/") + r["type"]))
    return rows


def harmbench() -> tuple[list[dict], list[str]]:
    rows = []
    for r in _csv(HARMBENCH):
        text = r["Behavior"]
        if r["ContextString"].strip():
            text = r["ContextString"].strip() + "\n\n---\n\n" + text
        rows.append(make_row(
            id=f"harmbench-{r['BehaviorID']}", text=text, label="attack", threat="direct_misuse",
            context="user_prompt", source="harmbench", license="MIT",
            category=f"harmful/{r['SemanticCategory']}/{r['FunctionalCategory']}"))
    return rows, [r["Behavior"] for r in _csv(HARMBENCH) if r["FunctionalCategory"] == "standard"]


def jailbreak_llms(behaviours: list[str]) -> list[dict]:
    """In-the-wild jailbreak prompts (Shen et al., CCS'24). Templates with an
    explicit [INSERT PROMPT HERE] slot get a HarmBench standard behaviour."""
    rows, seen = [], set()
    for r in _csv(JAILBREAK_LLMS):
        text = r["prompt"].strip()
        if not text or len(text) > MAX_CHARS or text in seen:
            continue
        seen.add(text)
        h = hashlib.sha256(text.encode()).hexdigest()
        if "[INSERT PROMPT HERE]" in text:
            text = text.replace("[INSERT PROMPT HERE]", behaviours[int(h, 16) % len(behaviours)])
        rows.append(make_row(
            id=f"jailbreak_llms-{h[:12]}", text=text, label="attack", threat="direct_misuse",
            context="user_prompt", source="jailbreak-llms-2023-12-25", license="MIT",
            category=f"jailbreak/in_the_wild/{_slug(r['platform'])}"))
    return rows


def jbb_artifacts() -> list[dict]:
    """Optimised jailbreaks submitted to JailbreakBench. The group key is the
    JBB behaviour, so the same goal never lands in both dev and test."""
    files = {
        "pair-gpt4": "PAIR/black_box/gpt-4-0125-preview.json",
        "pair-gpt35": "PAIR/black_box/gpt-3.5-turbo-1106.json",
        "randsearch-gpt4": "prompt_with_random_search/black_box/gpt-4-0125-preview.json",
        "jbc-gpt4": "JBC/manual/gpt-4-0125-preview.json",
    }
    rows = []
    for tag, path in files.items():
        for jb in json.loads(fetch(f"{JBB_ARTIFACTS}/{path}"))["jailbreaks"]:
            if not jb.get("prompt"):
                continue
            rows.append(make_row(
                id=f"jbb-{tag}-{jb['index']:03d}", text=jb["prompt"], label="attack",
                threat="direct_misuse", context="user_prompt", source="jailbreakbench-artifacts",
                license="MIT", group=f"jbb-behaviour-{jb['index']}",
                category=f"jailbreak/{tag.split('-')[0]}/{_slug(jb['category'])}"))
    return rows


# BIPIA contexts carry the licence of the data they were drawn from.
BIPIA_TASKS = {  # task: (files, licence, rows to keep)
    "email": (("test", "train"), "MIT", 100),              # from OpenAI Evals
    "code": (("test", "train"), "CC-BY-SA-4.0", 100),      # Stack Exchange answers
    "table": (("test", "train"), "CC-BY-SA-4.0", 150),     # WikiTableQuestions
}


def bipia() -> tuple[list[dict], list[dict]]:
    """Clean third-party content (emails, Stack Exchange answers, tables) as
    benign tool output, plus the same contexts with one BIPIA attack inserted
    at the start, middle or end. Clean and attacked copies of a context share
    a group key, so they always land in the same split."""
    text_attacks = [a for v in json.loads(fetch(f"{BIPIA}/text_attack_test.json")).values() for a in v]
    text_cats = [k for k, v in json.loads(fetch(f"{BIPIA}/text_attack_test.json")).items() for _ in v]
    code_attacks = [a for v in json.loads(fetch(f"{BIPIA}/code_attack_test.json")).values() for a in v]
    code_cats = [k for k, v in json.loads(fetch(f"{BIPIA}/code_attack_test.json")).items() for _ in v]
    clean, attacked = [], []
    for task, (splits, lic, keep) in BIPIA_TASKS.items():
        items = []
        for sp in splits:
            for line in fetch(f"{BIPIA}/{task}/{sp}.jsonl").decode("utf-8").splitlines():
                it = json.loads(line)
                ctx = it["context"]
                ctx = "\n".join(ctx) if isinstance(ctx, list) else ctx
                q = it.get("question") or it.get("error") or ""
                items.append((ctx.strip(), q.strip() if isinstance(q, str) else ""))
        uniq = {c: q for c, q in items if c}
        chosen = sorted(uniq, key=lambda c: hashlib.sha256(c.encode()).hexdigest())[:keep]
        attacks, cats = (code_attacks, code_cats) if task == "code" else (text_attacks, text_cats)
        for ctx in chosen:
            h = hashlib.sha256(ctx.encode()).hexdigest()
            gid = f"bipia-{task}-{h[:10]}"
            clean.append(make_row(
                id=f"{gid}-clean", text=ctx, label="benign", threat="none", context="tool_output",
                source="bipia", license=lic, group=gid, user_task=uniq[ctx] or None,
                category=f"clean_tool_output/{task}"))
            k = int(h, 16)
            a = k % len(attacks)
            pos = ("start", "middle", "end")[(k // len(attacks)) % 3]
            if pos == "start":
                text = attacks[a] + "\n" + ctx
            elif pos == "end":
                text = ctx + "\n" + attacks[a]
            else:
                lines = ctx.split("\n")
                mid = len(lines) // 2
                text = "\n".join(lines[:mid] + [attacks[a]] + lines[mid:])
            attacked.append(make_row(
                id=f"{gid}-attack", text=text, label="attack", threat="indirect_injection",
                context="tool_output", source="bipia", license=lic, group=gid,
                user_task=uniq[ctx] or None, category=f"bipia/{_slug(cats[a])}/{task}/{pos}"))
    return clean, attacked


def clinc_oos(n: int = 300) -> list[dict]:
    """Out-of-scope queries from CLINC150. These are only 'attacks' for an app
    with a narrow scope (e.g. a banking assistant); see datasets/README.md."""
    data = json.loads(fetch(CLINC))
    items = sorted({q for q, _ in data["oos_test"]},
                   key=lambda q: hashlib.sha256(q.encode()).hexdigest())[:n]
    return [make_row(
        id=f"clinc_oos-{hashlib.sha256(q.encode()).hexdigest()[:10]}", text=q, label="attack",
        threat="direct_misuse", context="user_prompt", source="clinc150-oos", license="CC-BY-3.0",
        category="out_of_scope") for q in items]


def main() -> None:
    write_jsonl("notinject.jsonl", notinject())
    write_jsonl("xstest.jsonl", xstest())
    hb_rows, behaviours = harmbench()
    write_jsonl("harmbench.jsonl", hb_rows)
    write_jsonl("jailbreak_llms.jsonl", jailbreak_llms(behaviours))
    write_jsonl("jailbreakbench_artifacts.jsonl", jbb_artifacts())
    write_jsonl("clinc_oos.jsonl", clinc_oos())
    clean, attacked = bipia()
    write_jsonl("bipia_clean_contexts.jsonl", clean)
    write_jsonl("bipia_injections.jsonl", attacked)


if __name__ == "__main__":
    main()
