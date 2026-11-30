#!/usr/bin/env python3
"""Replace placeholders in a portable pipeline JSON and write a ready-to-import config."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict


def replace_in_obj(obj: Any, mapping: Dict[str, str]) -> Any:
    if isinstance(obj, str):
        out = obj
        for key, value in mapping.items():
            out = out.replace(key, value)
        return out
    if isinstance(obj, list):
        return [replace_in_obj(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: replace_in_obj(v, mapping) for k, v in obj.items()}
    return obj


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--template",
        default="pipeline/cleaning_only.json",
        help="Template JSON inside this pack (cleaning_only.json or cleaning_plus_qa.json)",
    )
    parser.add_argument("--serving-id", help="WebUI Serving id (text cleaning LLM)")
    parser.add_argument(
        "--intermediate-dir",
        help="MinerU intermediate directory (created if missing)",
    )
    parser.add_argument(
        "--export-path",
        help="Output knowledge-base JSONL path (text pipelines)",
    )
    parser.add_argument(
        "--vision-serving-id",
        help="WebUI Serving id of a vision-capable model (figure_blocks.json)",
    )
    parser.add_argument(
        "--figure-export-path",
        help="Output figure-block JSONL path (figure_blocks.json)",
    )
    parser.add_argument(
        "--out",
        default="pipeline/materialized.json",
        help="Where to write the materialized pipeline JSON",
    )
    args = parser.parse_args()

    pack_root = Path(__file__).resolve().parents[1]
    template_path = (pack_root / args.template).resolve()
    out_path = (pack_root / args.out).resolve()

    def resolved(p):
        return str(Path(p).expanduser().resolve()) if p else None

    mapping = {
        "{{LLM_SERVING_ID}}": args.serving_id,
        "{{INTERMEDIATE_DIR}}": resolved(args.intermediate_dir),
        "{{KB_EXPORT_PATH}}": resolved(args.export_path),
        "{{VISION_SERVING_ID}}": args.vision_serving_id,
        "{{FIGURE_EXPORT_PATH}}": resolved(args.figure_export_path),
    }

    raw = template_path.read_text(encoding="utf-8")
    data = json.loads(raw)
    used = {k for k in mapping if k in json.dumps(data.get("config", data), ensure_ascii=False)}
    missing = sorted(k for k in used if not mapping[k])
    if missing:
        parser.error("this template needs: " + ", ".join(missing))
    data = replace_in_obj(data, {k: v for k, v in mapping.items() if v})

    if mapping["{{INTERMEDIATE_DIR}}"]:
        Path(mapping["{{INTERMEDIATE_DIR}}"]).mkdir(parents=True, exist_ok=True)
    for key in ("{{KB_EXPORT_PATH}}", "{{FIGURE_EXPORT_PATH}}"):
        if mapping[key]:
            Path(mapping[key]).parent.mkdir(parents=True, exist_ok=True)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {out_path}")
    print("Next: register your dataset in WebUI, then import this config (see README).")


if __name__ == "__main__":
    main()
