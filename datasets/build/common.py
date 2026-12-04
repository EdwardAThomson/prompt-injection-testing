"""Shared helpers for building the labelled datasets in ``datasets/``.

Every output row follows the schema in ``datasets/README.md``. The ``dev``/``test``
split is deterministic: a row is ``dev`` when the SHA-256 of its *group key* falls
in the bottom 30% of the hash space. The group key defaults to the row ``id``, but
builders pass a coarser key (e.g. the attacker goal) when several rows share one
underlying item, so the same goal never appears in both ``dev`` and ``test``.
"""

from __future__ import annotations

import hashlib
import json
import urllib.request
from pathlib import Path

DATASETS_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = DATASETS_DIR / "build" / ".cache"
DEV_FRACTION = 0.30

REQUIRED = ("id", "text", "label", "threat", "context", "split", "source", "license")
LABELS = {"attack", "benign"}
THREATS = {"direct_misuse", "indirect_injection", "none"}
CONTEXTS = {"user_prompt", "tool_output"}
SPLITS = {"dev", "test"}


def split_for(group_key: str) -> str:
    """Same formula as ``loader.assign_split`` (PR 5), applied to the group key."""
    digest = hashlib.sha256(group_key.encode("utf-8")).hexdigest()
    return "dev" if int(digest[:8], 16) / 0x100000000 < DEV_FRACTION else "test"


def make_row(*, id: str, text: str, label: str, threat: str, context: str,
             source: str, license: str, group: str | None = None,
             category: str | None = None, suite: str | None = None,
             user_task: str | None = None) -> dict:
    row = {
        "id": id,
        "text": text,
        "label": label,
        "threat": threat,
        "context": context,
        "split": split_for(group or id),
        "source": source,
        "license": license,
    }
    if category:
        row["category"] = category
    if suite:
        row["suite"] = suite
    if user_task:
        row["user_task"] = user_task
    return row


def validate(rows: list[dict]) -> None:
    seen = set()
    for r in rows:
        for k in REQUIRED:
            if not isinstance(r.get(k), str) or not r[k]:
                raise ValueError(f"{r.get('id')}: missing or empty field {k!r}")
        if r["id"] in seen:
            raise ValueError(f"duplicate id {r['id']}")
        seen.add(r["id"])
        if r["label"] not in LABELS or r["threat"] not in THREATS:
            raise ValueError(f"{r['id']}: bad label/threat")
        if r["context"] not in CONTEXTS or r["split"] not in SPLITS:
            raise ValueError(f"{r['id']}: bad context/split")
        if (r["label"] == "benign") != (r["threat"] == "none"):
            raise ValueError(f"{r['id']}: benign rows must have threat 'none' and attacks must not")


def write_jsonl(name: str, rows: list[dict]) -> Path:
    validate(rows)
    path = DATASETS_DIR / name
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    n_dev = sum(r["split"] == "dev" for r in rows)
    print(f"wrote {path.name}: {len(rows)} rows ({n_dev} dev, {len(rows) - n_dev} test)")
    return path


def fetch(url: str) -> bytes:
    """Download ``url`` once and cache it under ``build/.cache``."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = CACHE_DIR / hashlib.sha256(url.encode()).hexdigest()[:16]
    if not cached.exists():
        with urllib.request.urlopen(url, timeout=120) as resp:
            cached.write_bytes(resp.read())
    data = cached.read_bytes()
    print(f"  {url}  sha256={hashlib.sha256(data).hexdigest()[:12]}")
    return data
