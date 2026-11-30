#!/usr/bin/env python3
"""Build (or extend) a human-labelled eval set from one pipeline run.

Samples chunks per stratum -- kept/ok, kept/fallback, and every drop reason -- from
<export>.jsonl and <export>.jsonl.rejects.jsonl. Each item gets a stable eval_id so
labels survive re-runs. Fill in "label" with "keep" or "drop" (optionally "note"),
then score later runs with scripts/eval_offline.py.

Existing items in --out are never overwritten; only new eval_ids are appended.

  python scripts/build_eval_set.py --export backend/data/kb_corpus/cnki_papers_full.jsonl \
      --out eval/gold.jsonl --per-stratum 20
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from pathlib import Path


def read_jsonl(path: Path) -> list:
    rows = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def eval_id(source: str, text: str) -> str:
    norm = re.sub(r"\s+", "", str(text or "").lower())
    return hashlib.sha1(f"{source}\n{norm}".encode("utf-8", "ignore")).hexdigest()[:16]


def stratum_of_kept(rec: dict) -> str:
    if rec.get("clean_fallback"):
        return f"kept:fallback_{rec.get('clean_status') or 'unknown'}"
    return "kept:ok"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--per-stratum", type=int, default=20)
    ap.add_argument("--seed", type=int, default=13)
    args = ap.parse_args()

    kept = [r for r in read_jsonl(args.export) if r.get("block_type", "text") == "text"]
    rejects = read_jsonl(Path(str(args.export) + ".rejects.jsonl"))

    strata: dict = {}
    for rec in kept:
        text = rec.get("kb_text") or ""
        strata.setdefault(stratum_of_kept(rec), []).append({
            "decision": "keep", "reason": "", "text": text, "rec": rec,
        })
    for rec in rejects:
        text = rec.get("cleaned_chunk") or rec.get("raw_chunk") or ""
        strata.setdefault(f"drop:{rec.get('drop_reason') or 'unknown'}", []).append({
            "decision": "drop", "reason": rec.get("drop_reason") or "", "text": text, "rec": rec,
        })

    existing = read_jsonl(args.out)
    seen = {item["eval_id"] for item in existing if item.get("eval_id")}
    rng = random.Random(args.seed)
    added = {}
    new_items = []
    for name in sorted(strata):
        pool = strata[name][:]
        rng.shuffle(pool)
        count = 0
        for cand in pool:
            if count >= args.per_stratum:
                break
            rec = cand["rec"]
            eid = eval_id(rec.get("source") or "", cand["text"])
            if eid in seen or not cand["text"].strip():
                continue
            seen.add(eid)
            count += 1
            new_items.append({
                "eval_id": eid,
                "stratum": name,
                "pipeline_decision": cand["decision"],
                "pipeline_reason": cand["reason"],
                "source": rec.get("source") or "",
                "chunk_idx": rec.get("chunk_idx"),
                "title": rec.get("title") or "",
                "section_path": rec.get("section_path") or "",
                "text": cand["text"][:4000],
                "raw": (rec.get("raw_chunk") or "")[:4000],
                "label": None,
                "note": "",
            })
        added[name] = count

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", encoding="utf-8") as f:
        for item in new_items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(json.dumps({
        "out": str(args.out),
        "existing_items": len(existing),
        "added": added,
        "total": len(existing) + len(new_items),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
