#!/usr/bin/env python3
"""Offline evaluation of the KB cleaning pipeline. No LLM calls.

score    Compare the pipeline's keep/drop decisions in an export against human labels
         in a gold file built by scripts/build_eval_set.py.

  python scripts/eval_offline.py score --gold eval/gold.jsonl \
      --export backend/data/kb_corpus/cnki_papers_full.jsonl

compare  Diff two exports (e.g. before/after a rule change): rows added/removed/changed,
         per-source chunk deltas, clean_status mix and field coverage.

  python scripts/eval_offline.py compare --old old.jsonl --new new.jsonl
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from build_eval_set import eval_id, read_jsonl


def current_decisions(export: Path) -> tuple:
    by_id, by_pos = {}, {}
    for rec in read_jsonl(export):
        if rec.get("block_type", "text") != "text":
            continue
        entry = ("keep", "")
        by_id[eval_id(rec.get("source") or "", rec.get("kb_text") or "")] = entry
        by_pos[(rec.get("source") or "", rec.get("chunk_idx"))] = entry
    for rec in read_jsonl(Path(str(export) + ".rejects.jsonl")):
        entry = ("drop", rec.get("drop_reason") or "")
        text = rec.get("cleaned_chunk") or rec.get("raw_chunk") or ""
        by_id[eval_id(rec.get("source") or "", text)] = entry
        by_pos[(rec.get("source") or "", rec.get("chunk_idx"))] = entry
    for rec in read_jsonl(Path(str(export) + ".doc_rejects.jsonl")):
        by_pos[(rec.get("source") or "", "*")] = ("drop", f"doc:{rec.get('reason')}")
    return by_id, by_pos


def score(args) -> dict:
    gold = [g for g in read_jsonl(args.gold) if g.get("label") in ("keep", "drop")]
    by_id, by_pos = current_decisions(args.export)
    matrix = Counter()
    false_drops = Counter()
    missed_drops = Counter()
    unmatched = 0
    for g in gold:
        hit = (
            by_id.get(g["eval_id"])
            or by_pos.get((g.get("source") or "", g.get("chunk_idx")))
            or by_pos.get((g.get("source") or "", "*"))
        )
        if hit is None:
            unmatched += 1
            continue
        decision, reason = hit
        matrix[(g["label"], decision)] += 1
        if g["label"] == "keep" and decision == "drop":
            false_drops[reason] += 1
        if g["label"] == "drop" and decision == "keep":
            missed_drops[g.get("stratum") or ""] += 1

    tp = matrix[("drop", "drop")]
    fp = matrix[("keep", "drop")]
    fn = matrix[("drop", "keep")]
    tn = matrix[("keep", "keep")]
    matched = tp + fp + fn + tn
    return {
        "labelled": len(gold),
        "matched": matched,
        "unmatched": unmatched,
        "accuracy": round((tp + tn) / matched, 4) if matched else None,
        "drop_precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "drop_recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "confusion": {f"label={a},pipeline={b}": n for (a, b), n in sorted(matrix.items())},
        "false_drops_by_reason": dict(false_drops.most_common()),
        "missed_drops_by_stratum": dict(missed_drops.most_common()),
    }


def summarize(rows: list) -> dict:
    text = [r for r in rows if r.get("block_type", "text") == "text"]
    n = len(text) or 1
    return {
        "rows": len(rows),
        "text_rows": len(text),
        "figure_rows": len(rows) - len(text),
        "sources": len({r.get("source") for r in text}),
        "avg_chars": round(sum(len(r.get("kb_text") or "") for r in text) / n, 1),
        "clean_status": dict(Counter(r.get("clean_status") or "n/a" for r in text).most_common()),
        "coverage": {
            field: round(sum(1 for r in text if r.get(field) not in (None, "", [])) / n, 4)
            for field in ("title", "year", "section_path", "page_start", "doi", "glossary_terms", "figure_refs")
        },
    }


def compare(args) -> dict:
    old = read_jsonl(args.old)
    new = read_jsonl(args.new)
    old_by = {r.get("kb_id"): r for r in old if r.get("kb_id")}
    new_by = {r.get("kb_id"): r for r in new if r.get("kb_id")}
    changed = [k for k in old_by.keys() & new_by.keys() if old_by[k].get("kb_text") != new_by[k].get("kb_text")]
    per_old = Counter(r.get("source") for r in old)
    per_new = Counter(r.get("source") for r in new)
    deltas = {s: per_new[s] - per_old[s] for s in per_old.keys() | per_new.keys() if per_new[s] != per_old[s]}
    biggest = sorted(deltas.items(), key=lambda kv: abs(kv[1]), reverse=True)[: args.top]
    return {
        "old": summarize(old),
        "new": summarize(new),
        "kb_id_added": len(new_by.keys() - old_by.keys()),
        "kb_id_removed": len(old_by.keys() - new_by.keys()),
        "kb_id_text_changed": len(changed),
        "sources_only_in_old": sorted(s for s in per_old if s not in per_new)[: args.top],
        "sources_only_in_new": sorted(s for s in per_new if s not in per_old)[: args.top],
        "largest_chunk_count_changes": dict(biggest),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--gold", required=True, type=Path)
    s.add_argument("--export", required=True, type=Path)
    c = sub.add_parser("compare")
    c.add_argument("--old", required=True, type=Path)
    c.add_argument("--new", required=True, type=Path)
    c.add_argument("--top", type=int, default=20)
    args = ap.parse_args()
    result = score(args) if args.cmd == "score" else compare(args)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
