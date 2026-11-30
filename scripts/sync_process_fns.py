#!/usr/bin/env python3
"""Inject pipeline/process_fns + pipeline/figure_fns into the pipeline JSON templates.

The .py files are the single source of truth. Edit them, then run this before
materialize / publish / import. Also applies config-level fixes (Chinese
tokenizer, soft fidelity filter, figure system prompt).
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

TEXT_FNS: List[Tuple[str, str]] = [
    ("process_fns/03_stitch_broken_tables.py", "stitch_broken_tables"),
    ("process_fns/05_prepare_kb_chunks.py", "prepare_kb_chunks"),
    ("process_fns/08_quality_gate.py", "quality_gate"),
    ("process_fns/09_keep_body_chunks.py", "keep_body_chunks"),
    ("process_fns/10_export_kb_corpus.py", "export_kb_corpus"),
]

FIGURE_FNS: List[Tuple[str, str]] = [
    ("figure_fns/01_extract_figure_jobs.py", "extract_figure_jobs"),
    ("figure_fns/03_assemble_figure_blocks.py", "assemble_figure_blocks"),
]

TARGETS: List[Tuple[str, List[Tuple[str, str]], str]] = [
    ("pipeline/cleaning_only.json", TEXT_FNS, "text"),
    ("pipeline/cleaning_plus_qa.json", TEXT_FNS, "text"),
    ("pipeline/figure_blocks.json", FIGURE_FNS, "figure"),
]

FIGURE_SYSTEM_PROMPT = (
    "你是论文插图说明助手。只根据用户给出的图像、图注、图例和正文提及，"
    "用简体中文写出可与正文一起检索的图像说明。"
    "不要编造图中看不清的数字，不要输出 Markdown 标题或列表。"
)


def load_fn_source(path: Path, def_name: str) -> str:
    text = path.read_text(encoding="utf-8")
    m = re.search(rf"(?m)^def {re.escape(def_name)}\(", text)
    if not m:
        raise SystemExit(f"def {def_name} not found in {path}")
    return text[m.start():].rstrip() + "\n"


def load_glossary(pipeline_dir: Path) -> List[list]:
    path = pipeline_dir / "glossary.tsv"
    entries = []
    if not path.is_file():
        return entries
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        canonical, _, variants = line.partition("\t")
        entries.append([canonical.strip(), [v.strip() for v in variants.split("|") if v.strip()]])
    return entries


def load_sources(pipeline_dir: Path, fns: List[Tuple[str, str]]) -> Dict[str, str]:
    glossary = json.dumps(load_glossary(pipeline_dir), ensure_ascii=True)
    return {
        def_name: load_fn_source(pipeline_dir / rel, def_name).replace("{{GLOSSARY_JSON}}", glossary)
        for rel, def_name in fns
    }


def find_nodes(data: dict) -> List[dict]:
    for key in ("ops", "operators", "nodes", "steps"):
        val = data.get(key)
        if isinstance(val, list) and val and isinstance(val[0], dict) and "name" in val[0]:
            return val
    cfg = data.get("config")
    if isinstance(cfg, dict):
        return find_nodes(cfg)
    raise SystemExit("Could not find operator list in pipeline JSON")


def inject(obj: Any, sources: Dict[str, str], counter: List[int]) -> Any:
    if isinstance(obj, list):
        return [inject(x, sources, counter) for x in obj]
    if isinstance(obj, dict):
        if obj.get("name") == "process_fn":
            val = obj.get("value")
            if isinstance(val, list) and val and isinstance(val[0], str):
                src = val[0]
                for def_name, body in sources.items():
                    if src.lstrip().startswith(f"def {def_name}("):
                        counter[0] += 1
                        return {**obj, "value": [body]}
        return {k: inject(v, sources, counter) for k, v in obj.items()}
    return obj


def quality_gate_node(location: Any) -> dict:
    return {
        "name": "PandasOperator",
        "params": {
            "init": [
                {
                    "name": "process_fn",
                    "default_value": None,
                    "kind": "POSITIONAL_OR_KEYWORD",
                    "value": ["def quality_gate(df):\n    raise NotImplementedError\n"],
                }
            ],
            "run": [
                {"name": "storage", "default_value": None, "kind": "POSITIONAL_OR_KEYWORD", "value": None},
                {"name": "output_key", "default_value": None, "kind": "POSITIONAL_OR_KEYWORD", "value": ""},
            ],
        },
        "location": location,
        "comment": "Quality gate: drop short/broken/repetitive/number-inventing chunks; each drop gets a reason in <export>.rejects.jsonl.",
    }


def replace_general_filter(data: dict) -> None:
    nodes = find_nodes(data)
    for i, node in enumerate(nodes):
        if node.get("name") != "GeneralFilter":
            continue
        rules = json.dumps((node.get("params") or {}).get("init") or [], ensure_ascii=False)
        if "cleaned_chunk" in rules:
            nodes[i] = quality_gate_node(node.get("location"))


def patch_tokenizer_and_filters(data: dict) -> None:
    replace_general_filter(data)
    for node in find_nodes(data):
        if node.get("name") == "KBCChunkGenerator":
            for p in (node.get("params") or {}).get("init") or []:
                if p.get("name") == "tokenizer_name":
                    p["value"] = "bert-base-chinese"
            node["comment"] = (
                "Chunk with bert-base-chinese (token budget = chunk_size, recursive)."
            )
        if node.get("name") == "GeneralFilter":
            for p in (node.get("params") or {}).get("init") or []:
                if p.get("name") == "filter_rules" and isinstance(p.get("value"), list):
                    p["value"] = [
                        (
                            'lambda df: (~df["fidelity_severe"].fillna(False)) '
                            'if "fidelity_severe" in df.columns '
                            'else df["fidelity_ok"].fillna(True)'
                        )
                        if isinstance(rule, str) and "fidelity_ok" in rule
                        else rule
                        for rule in p["value"]
                    ]


def patch_figure_nodes(data: dict) -> None:
    for node in find_nodes(data):
        if node.get("name") == "PromptedVQAGenerator":
            for p in (node.get("params") or {}).get("init") or []:
                if p.get("name") == "system_prompt":
                    p["value"] = FIGURE_SYSTEM_PROMPT


def bump_version(data: dict, kind: str) -> None:
    data["version"] = "2.2.0" if kind == "text" else "2.0.0"
    tag = "kb-clean-2.2" if kind == "text" else "kb-figure-2.0"
    desc = str(data.get("description") or "")
    if tag in desc:
        return
    if kind == "text":
        extra = (
            "Document gate, PII masking, classified-marker drop, section/page provenance, "
            "drift/negation/term fidelity, cross-export near-dup, glossary tags (kb-clean-2.2)."
        )
    else:
        extra = (
            "Caption/legend/body-mention binding, logo & tiny-image filtering, "
            "skip already-described figures, description QA, incremental export (kb-figure-2.0)."
        )
    data["description"] = desc.rstrip(".") + ". " + extra


def patch_config(data: dict, kind: str) -> None:
    if kind == "text":
        patch_tokenizer_and_filters(data)
    else:
        patch_figure_nodes(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack-root", default=None)
    args = parser.parse_args()
    pack_root = Path(args.pack_root or Path(__file__).resolve().parents[1])
    pipeline_dir = pack_root / "pipeline"

    for rel, fns, kind in TARGETS:
        path = pack_root / rel
        if not path.exists():
            print(f"skip missing {path}")
            continue
        sources = load_sources(pipeline_dir, fns)
        data = json.loads(path.read_text(encoding="utf-8"))
        patch_config(data, kind)
        counter = [0]
        data = inject(data, sources, counter)
        bump_version(data, kind)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{path.name}: injected {counter[0]} process_fn(s)")


if __name__ == "__main__":
    main()
