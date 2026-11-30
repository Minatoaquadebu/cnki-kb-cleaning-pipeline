#!/usr/bin/env python3
"""Push process_fns / figure_fns into a local DataFlow-WebUI pipeline_registry.json.

Each target pipeline keeps its own export file under <registry dir>/kb_corpus/.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK / "scripts"))
from sync_process_fns import (  # noqa: E402
    FIGURE_FNS,
    TEXT_FNS,
    inject,
    load_sources,
    patch_config,
)

# pipeline id -> (kind, export file name under kb_corpus/)
TARGETS: Dict[str, Tuple[str, str]] = {
    "bab85d76-6abd-428e-acc2-9d987fa1785e": ("text", "cnki_wechat_trial4.jsonl"),
    "5858ed12-2567-46b8-8601-94a1c4e25973": ("text", "cnki_papers_full.jsonl"),
    "cdedf66e-bff2-4d27-a7b2-a7db7bca58e1": ("text", "github_pack_test.jsonl"),
    "b16044e9-df7c-4c84-8453-731446e9a639": ("text", "cnki_trial12.jsonl"),
    "efb127e9-a0c9-4f7f-b111-a8c19f1f930c": ("figure", "cnki_figure_blocks.jsonl"),
    "486870a4-5d9e-4a76-a9b3-a35d398ab29c": ("figure", "cnki_figure_blocks_trial10.jsonl"),
}

PLACEHOLDER = {"text": "{{KB_EXPORT_PATH}}", "figure": "{{FIGURE_EXPORT_PATH}}"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True, help="backend/data/pipeline_registry.json")
    parser.add_argument("--ids", nargs="*", default=list(TARGETS))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    registry_path = Path(args.registry).resolve()
    kb_dir = registry_path.parent / "kb_corpus"
    data = json.loads(registry_path.read_text(encoding="utf-8"))
    pipelines: Dict[str, Any] = data.get("pipelines") or data
    pipeline_dir = PACK / "pipeline"
    base = {
        "text": load_sources(pipeline_dir, TEXT_FNS),
        "figure": load_sources(pipeline_dir, FIGURE_FNS),
    }

    for pid in args.ids:
        if pid not in TARGETS:
            print(f"unknown target {pid}; add it to TARGETS")
            continue
        pl = pipelines.get(pid)
        if not pl or not isinstance(pl.get("config"), dict):
            print(f"missing {pid}")
            continue
        kind, export_name = TARGETS[pid]
        export_path = str(kb_dir / export_name)
        sources = {
            name: body.replace(PLACEHOLDER[kind], export_path)
            for name, body in base[kind].items()
        }
        patch_config({"config": pl["config"]}, kind)
        counter = [0]
        pl["config"] = inject(pl["config"], sources, counter)
        print(f"{pid[:8]} [{kind}] injected {counter[0]} fn(s) -> {export_path}")

    if args.dry_run:
        print("dry-run: not writing")
        return
    registry_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {registry_path}")


if __name__ == "__main__":
    main()
