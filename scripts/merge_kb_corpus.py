#!/usr/bin/env python3
"""Merge a text KB JSONL and a figure-block JSONL into one new KB file.

Inputs are left untouched. Figures whose description failed QA (desc_ok false)
are skipped unless --include-failed is given. Every output row has block_type
("text" or "figure") and kb_text.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, Iterator


def read_jsonl(path: Path) -> Iterator[dict]:
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", required=True, help="Text KB JSONL (export_kb_corpus output)")
    parser.add_argument("--figures", required=True, help="Figure JSONL (assemble_figure_blocks output)")
    parser.add_argument("--out", required=True, help="Merged JSONL to write (must differ from inputs)")
    parser.add_argument("--include-failed", action="store_true")
    args = parser.parse_args()

    text_path, fig_path, out_path = (Path(p).resolve() for p in (args.text, args.figures, args.out))
    if out_path in (text_path, fig_path):
        parser.error("--out must be a new file")

    merged: Dict[str, dict] = {}
    counts = {"text": 0, "figure": 0, "figure_skipped": 0}
    for rec in read_jsonl(text_path):
        rec.setdefault("block_type", "text")
        key = str(rec.get("kb_id") or "")
        if key and rec.get("kb_text"):
            merged[key] = rec
            counts["text"] += 1
    for rec in read_jsonl(fig_path):
        if not args.include_failed and rec.get("desc_ok") is False:
            counts["figure_skipped"] += 1
            continue
        rec.setdefault("block_type", "figure")
        key = str(rec.get("kb_id") or rec.get("figure_id") or "")
        if key and rec.get("kb_text"):
            merged["fig:" + key] = rec
            counts["figure"] += 1

    # Link text chunks to the figure blocks they mention ("如图2所示" -> 图2 of the same source)
    fig_index: Dict[tuple, str] = {}
    for key, rec in merged.items():
        if rec.get("block_type") == "figure" and rec.get("figure_label"):
            fig_index[(str(rec.get("source") or ""), str(rec["figure_label"]).replace(" ", ""))] = key
    linked = 0
    for rec in merged.values():
        if rec.get("block_type") != "text" or not rec.get("figure_refs"):
            continue
        source = str(rec.get("source") or "")
        related = [
            fig_index[(source, label)]
            for label in str(rec["figure_refs"]).split(",")
            if (source, label) in fig_index
        ]
        if related:
            rec["related_figures"] = related
            linked += 1
    counts["text_linked_to_figures"] = linked

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for rec in merged.values():
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(json.dumps({**counts, "written": len(merged), "out": str(out_path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
