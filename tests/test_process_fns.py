"""Unit tests for process_fns (no WebUI / LLM required)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

PACK = Path(__file__).resolve().parents[1]
FN_DIR = PACK / "pipeline" / "process_fns"
SCRIPTS = PACK / "scripts"

BODY = "核反应堆安全分析需要综合考虑热工水力、中子物理和结构力学等多方面因素。" * 12


def load(filename: str, name: str, export_path: Path | None = None, glossary=None):
    src = (FN_DIR / filename).read_text(encoding="utf-8")
    if export_path is not None:
        src = src.replace("{{KB_EXPORT_PATH}}", str(export_path))
    if glossary is not None:
        src = src.replace("{{GLOSSARY_JSON}}", json.dumps(glossary, ensure_ascii=True))
    ns: dict = {}
    exec(compile(src, filename, "exec"), ns, ns)
    return ns[name]


def read_jsonl(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


@pytest.fixture(scope="module")
def prepare():
    return load("05_prepare_kb_chunks.py", "prepare_kb_chunks")


@pytest.fixture(scope="module")
def keep_body():
    return load("09_keep_body_chunks.py", "keep_body_chunks")


def row(raw, cleaned=None, source="a.md", kind="markdown", **extra):
    return {"source": source, "kind": kind, "raw_chunk": raw,
            "cleaned_chunk": raw if cleaned is None else cleaned, **extra}


# ---------- prepare_kb_chunks: metadata and number fidelity ----------

def test_meta_pdf_not_auto_cnki(prepare):
    out = prepare(pd.DataFrame([row("产值达到1000万元。", source=r"D:\papers\research\my_paper.pdf", kind="pdf")]))
    assert out.iloc[0]["doc_type"] == "pdf"
    assert bool(out.iloc[0]["fidelity_ok"]) is True


def test_year_from_stem_not_path(prepare):
    out = prepare(pd.DataFrame([row("正文内容足够长" * 5, source=r"D:\archive_2019\papers\2024-03-01_碳捕集技术.pdf", kind="cnki")]))
    assert out.iloc[0]["year"] == "2024"
    assert out.iloc[0]["doc_date"] == "2024-03-01"
    assert out.iloc[0]["doc_type"] == "cnki"


def test_fidelity_number_format_not_invented(prepare):
    out = prepare(pd.DataFrame([row("压力为 1 000 kPa，约为 1.20 MPa。", "压力为1000 kPa，约为1.2 MPa。")]))
    assert bool(out.iloc[0]["fidelity_ok"]) is True
    assert int(out.iloc[0]["invented_number_count"]) == 0


def test_spaced_digits_in_formulas_not_invented(prepare):
    raw = "含 $^ 3 \\mathrm { H } < 3 . 7 \\times 1 0 ^ { 4 } \\mathrm { B q } / \\mathrm { L } )$，温度 $7 0 0 ~ ^ { \\circ } \\mathrm { C }$"
    cleaned = "含 ³H < 3.7×10^4 Bq/L)，温度 700 °C"
    out = prepare(pd.DataFrame([row(raw, cleaned)]))
    assert out.iloc[0]["invented_numbers"] == ""
    unpaired = "约 $4 kg，同位素有 ^ { 9 5 } \\mathrm { M o } 、^ { 9 7 } Mo 和 ^ { 1 0 0 } Mo"
    out = prepare(pd.DataFrame([row(unpaired, "约 4 kg，同位素有 95Mo、97Mo 和 100Mo")]))
    assert out.iloc[0]["invented_numbers"] == ""


def test_fidelity_severe_many_new_numbers(prepare):
    out = prepare(pd.DataFrame([row("实验完成。", "实验得到 11、22、33、44、55 五个结果。")]))
    assert bool(out.iloc[0]["fidelity_severe"]) is True
    assert bool(out.iloc[0]["fidelity_ok"]) is False


# ---------- prepare_kb_chunks: cleaning fidelity and fallback ----------

def status_of(prepare, raw, cleaned):
    out = prepare(pd.DataFrame([row(raw, cleaned)]))
    return out.iloc[0]


def test_failed_cleaning_falls_back_to_raw(prepare):
    r = status_of(prepare, "原文内容保持不变。" * 3, "None")
    assert r["clean_status"] == "failed"
    assert bool(r["clean_fallback"]) is True
    assert r["kb_text"].startswith("原文内容保持不变")


def test_truncated(prepare):
    r = status_of(prepare, BODY, BODY[:40])
    assert r["clean_status"] == "truncated"
    assert r["kb_text"] == BODY


def test_drifted(prepare):
    raw = "".join(f"第{i}号燃料组件在堆芯第{i + 3}区的燃耗达到设计值。" for i in range(6))
    cleaned = (
        "量子计算利用叠加和纠缠原理实现并行运算，在密码学和材料模拟方面具有潜在优势，"
        "但目前仍受退相干和纠错开销限制，距离实用化尚需时日，各国都在加紧布局相关研究与产业。"
    )
    assert status_of(prepare, raw, cleaned)["clean_status"] == "drifted"


def test_negation_loss(prepare):
    raw = "该阀门不得在高温下开启，操作人员未经培训不能进入，系统无冗余时禁止运行。"
    cleaned = "该阀门可以在高温下开启，操作人员经过培训能够进入，系统有冗余时允许运行。"
    assert status_of(prepare, raw, cleaned)["clean_status"] == "negation_loss"


def test_term_loss(prepare):
    raw = "采用 PWR 与 HTGR 堆型，使用 LIBS、AMS 和 ICP-MS 测量 U235 含量。"
    cleaned = "采用压水堆与高温气冷堆两种堆型，使用激光光谱、加速器质谱和质谱联用测量铀含量。"
    assert status_of(prepare, raw, cleaned)["clean_status"] == "term_loss"


def test_elision_marker_and_leaked_instructions_removed(prepare):
    leak = "\n\nProcessing Steps:\n1. [Tag Analysis] Classify markup tags\n2. [Reference Extraction] Isolate images/tables\n5. [Final Output] Generate cleaned text"
    r = status_of(prepare, BODY, BODY + " /*...*/" + leak)
    assert r["clean_status"] == "ok"
    assert "/*...*/" not in r["kb_text"] and "Processing" not in r["kb_text"]


def test_prompt_leak_inside_text_falls_back(prepare):
    r = status_of(prepare, BODY, "Processing Steps: [Tag Analysis] " + BODY)
    assert r["clean_status"] == "prompt_leak"
    assert r["kb_text"] == BODY


def test_term_check_tolerates_respacing_captions_and_superscripts(prepare):
    raw = (
        "Thethree popularastrophysicalmethods were reviewed，处理能力为1m<sup>3</sup>，"
        "![](images/3e3fd3c6ad384dafa9a7bbb9609912e59a1bfaee818dc95a5bd09ecb8dccccc5.jpg) "
        "a—PSNR；b—NMSE；c—SSIM 图7 各算法对比 \\Sigma"
    )
    cleaned = (
        "The three popular astrophysical methods were reviewed，处理能力为1m^3，\n\n"
        "[Image: a—PSNR; b—NMSE; c—SSIM 图7 各算法对比] Σ"
    )
    assert status_of(prepare, raw, cleaned)["clean_status"] == "ok"


def test_faithful_cleaning_is_ok(prepare):
    r = status_of(prepare, BODY + "\n\n中国知网", BODY)
    assert r["clean_status"] == "ok"
    assert bool(r["clean_fallback"]) is False


# ---------- prepare_kb_chunks: sensitive info, boilerplate, glossary ----------

def test_pii_masked(prepare):
    t = "联系人邮箱 zhangsan@example.com，电话 13812345678，身份证 110101199001011234。"
    r = status_of(prepare, t, t)
    assert "[邮箱]" in r["kb_text"] and "[电话]" in r["kb_text"] and "[证件号]" in r["kb_text"]
    assert "13812345678" not in r["kb_text"]
    assert int(r["pii_masked"]) == 3


def test_classified_marker_flag(prepare):
    t = "密级：秘密\n" + BODY
    assert bool(status_of(prepare, t, t)["classified_marker"]) is True
    assert bool(status_of(prepare, BODY, BODY)["classified_marker"]) is False


def test_wechat_boilerplate_removed(prepare):
    t = BODY + "\n编辑：张三\n关注我们\n点击阅读原文"
    out = prepare(pd.DataFrame([row(t, source=r"D:\官微\2024-01-01_新闻.md")]))
    text = out.iloc[0]["kb_text"]
    assert "编辑" not in text and "关注我们" not in text and "阅读原文" not in text
    assert text.startswith("核反应堆")


def test_glossary_annotates_without_rewriting():
    fn = load("05_prepare_kb_chunks.py", "prepare_kb_chunks",
              glossary=[["压水堆(PWR)", ["PWR", "压水堆"]], ["快中子反应堆", ["快堆"]]])
    t = "该PWR机组与SPWRX装置对比。"
    out = fn(pd.DataFrame([row(t)]))
    assert out.iloc[0]["glossary_terms"] == "压水堆(PWR)"
    assert out.iloc[0]["kb_text"] == t


# ---------- prepare_kb_chunks: section path, pages, tables ----------

def test_section_path_and_page(prepare, tmp_path):
    doc = tmp_path / "doc1"
    doc.mkdir()
    sample = "样品制备段落：将样品在真空环境中加热至规定温度并保持足够时间以完成处理。"
    intro = "引言段落介绍研究背景，说明退役工程中放射性测量面临的主要困难与挑战。"
    md = (
        "# 某核设施退役技术研究\n\n摘要：本文研究核设施退役中的测量问题。\n\n"
        f"# 1 引言\n\n{intro}\n\n# 2 实验方法\n\n# 2.1 样品制备\n\n{sample}\n"
    )
    (doc / "full.md").write_text(md, encoding="utf-8")
    items = [
        {"type": "text", "text": "某核设施退役技术研究", "text_level": 1, "page_idx": 0},
        {"type": "text", "text": intro, "page_idx": 0},
        {"type": "text", "text": "2 实验方法", "text_level": 1, "page_idx": 1},
        {"type": "text", "text": sample, "page_idx": 2},
    ]
    (doc / "x_content_list.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    out = prepare(pd.DataFrame([
        row(intro, source="full.md", text_path=str(doc / "full.md")),
        row(sample, source="full.md", text_path=str(doc / "full.md")),
    ]))
    assert out.iloc[0]["section_path"] == "1 引言"
    assert int(out.iloc[0]["page_start"]) == 1
    assert out.iloc[1]["section_path"] == "2 实验方法 › 2.1 样品制备"
    assert int(out.iloc[1]["page_start"]) == 3
    assert out.iloc[1]["title"] == "某核设施退役技术研究"
    assert out.iloc[1]["context_header"] == "《某核设施退役技术研究》 › 2 实验方法 › 2.1 样品制备"
    assert out.iloc[1]["embed_text"].startswith("《某核设施退役技术研究》")


def test_document_title_not_a_section_and_replaces_ascii_stem(prepare, tmp_path):
    md = "# 示例论文：反应堆冷却回路监测\n\n## 3 结果与讨论\n\n" + BODY
    p = tmp_path / "sample_paper.md"
    p.write_text(md, encoding="utf-8")
    out = prepare(pd.DataFrame([row(BODY, source=str(p), text_path=str(p))]))
    assert out.iloc[0]["title"] == "示例论文:反应堆冷却回路监测"
    assert out.iloc[0]["author"] == ""
    assert out.iloc[0]["section_path"] == "3 结果与讨论"


def test_locate_with_tags_fullwidth_numbering_and_english_title(prepare, tmp_path):
    doc = tmp_path / "doc2"
    doc.mkdir()
    chunk = "<table><tr><td>温度</td><td>300</td></tr></table>\n\n表后说明文字，描述燃料组件在不同工况下的温度分布特征。"
    md = (
        "# 燃料组件温度研究\n\n# RESEARCH ON FUEL ASSEMBLY Temperature (Ⅲ)\n\n"
        "# 2 方法\n\n方法概述段落，介绍实验装置与测量手段的基本构成。\n\n# 2．1 测量\n\n" + chunk + "\n"
    )
    (doc / "full.md").write_text(md, encoding="utf-8")
    items = [
        {"type": "text", "text": "方法概述段落，介绍实验装置与测量手段的基本构成。", "page_idx": 0},
        {"type": "table", "page_idx": 1},
        {"type": "text", "text": "表后说明文字，描述燃料组件在不同工况下的温度分布特征。", "page_idx": 1},
    ]
    (doc / "a_content_list.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    out = prepare(pd.DataFrame([
        row(chunk, source="x.pdf", kind="cnki", text_path=str(doc / "full.md")),
        row("tr></table>\n\n表后说明文字，描述燃料组件在不同工况下的温度分布特征。<su",
            source="x.pdf", kind="cnki", text_path=str(doc / "full.md")),
    ]))
    assert out.iloc[0]["section_path"] == "2 方法 › 2.1 测量"
    assert pd.notna(out.iloc[0]["page_start"])
    assert int(out.iloc[1]["page_start"]) == 2


def test_term_check_ignores_markup(prepare):
    raw = "测得 CO<sub>2</sub>、NO<sub>x</sub>、SO<sub>2</sub>、H<sub>2</sub>O 与 CH<sub>4</sub> 的浓度变化，PWR 工况。"
    cleaned = "测得 CO2、NOx、SO2、H2O 与 CH4 的浓度变化，PWR 工况。"
    assert status_of(prepare, raw, cleaned)["clean_status"] == "ok"


@pytest.mark.parametrize("front,year", [
    ("中图分类号：TL249 文献标志码 <sub>：</sub>A 文章编号 <sub>：</sub>1000－6931（2020）S0－0240－06", "2020"),
    ("DOI: 10.16207/j.cnki.1009-4490.2017.01.010", "2017"),
    ("doi:10.19964/j.issn.1006-4990.2024-0030", "2024"),
    ("doi:10.3969/j.issn.2095-6223.2015.06.001", "2015"),
    ("核化学与放射化学 2019年第3期", "2019"),
])
def test_year_from_front_matter(prepare, tmp_path, front, year):
    p = tmp_path / "full.md"
    p.write_text("# 某研究进展\n\n" + front + "\n\n" + BODY, encoding="utf-8")
    out = prepare(pd.DataFrame([row(BODY, source=str(p), kind="cnki", text_path=str(p))]))
    assert out.iloc[0]["year"] == year


def test_page_empty_without_mineru_output(prepare):
    out = prepare(pd.DataFrame([row(BODY)]))
    assert pd.isna(out.iloc[0]["page_start"])
    assert out.iloc[0]["section_path"] == ""


def test_table_header_carried_to_next_chunk(prepare):
    c0 = "参数如下\n\n| 参数 | 数值 |\n| --- | --- |\n| 温度 | 300 |"
    c1 = "| 压力 | 15 |\n| 流量 | 20 |"
    out = prepare(pd.DataFrame([row(c0, chunk_idx=0), row(c1, chunk_idx=1)]))
    lines = out.iloc[1]["kb_text"].splitlines()
    assert lines[0] == "| 参数 | 数值 |"
    assert lines[1].startswith("| ---")


def test_table_caption_carried_to_next_chunk(prepare):
    c0 = "实验条件见下表。\n\n表3 实验条件"
    c1 = "| 条件 | 值 |\n| --- | --- |\n| 温度 | 300 |"
    out = prepare(pd.DataFrame([row(c0, chunk_idx=0), row(c1, chunk_idx=1)]))
    assert out.iloc[1]["kb_text"].startswith("表3 实验条件")


# ---------- stitch_broken_tables: document gate and clean cache ----------

def write_doc(root: Path, stem: str, text: str) -> str:
    p = root / f"{stem}.md"
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_document_gate(tmp_path):
    export = tmp_path / "kb.jsonl"
    stitch = load("03_stitch_broken_tables.py", "stitch_broken_tables", export)
    docs = {
        "good": write_doc(tmp_path, "good", "# 题目\n摘要：研究内容。\n" + BODY),
        "empty": write_doc(tmp_path, "empty", "# x\n短"),
        "classified": write_doc(tmp_path, "classified", "密级：秘密\n" + BODY),
        "non_article": write_doc(tmp_path, "2024_征稿启事", BODY),
        "garbled": write_doc(tmp_path, "garbled", "─┼" * 300),
    }
    df = pd.DataFrame([{"source": p, "text_path": p, "raw_chunk": "块内容" * 10} for p in docs.values()])
    out = stitch(df)
    assert list(out["source"]) == [docs["good"]]
    reasons = {Path(r["source"]).stem: r["reason"] for r in read_jsonl(Path(str(export) + ".doc_rejects.jsonl"))}
    assert reasons == {
        "empty": "empty_parse",
        "classified": "classified_marker",
        "2024_征稿启事": "non_article",
        "garbled": "garbled_parse",
    }


def test_all_rejected_keeps_placeholder_then_dropped(tmp_path):
    export = tmp_path / "kb.jsonl"
    stitch = load("03_stitch_broken_tables.py", "stitch_broken_tables", export)
    prep = load("05_prepare_kb_chunks.py", "prepare_kb_chunks", export)
    p = write_doc(tmp_path, "empty", "短")
    out = stitch(pd.DataFrame([{"source": p, "text_path": p, "raw_chunk": "块内容" * 10}]))
    assert len(out) == 1 and bool(out.iloc[0]["gate_placeholder"]) is True
    out["cleaned_chunk"] = out["raw_chunk"]
    assert len(prep(out)) == 0


def test_short_chunks_merged_without_overlap(tmp_path):
    stitch = load("03_stitch_broken_tables.py", "stitch_broken_tables")
    overlap = "相邻两块之间由切块器重复保留的一段交界文字。"
    a = BODY + overlap
    b = overlap + "结论很短。"
    c = "另一篇文献的短块。"
    out = stitch(pd.DataFrame([row(a), row(b), row(c, source="b.md")]))
    assert list(out["raw_chunk"]) == [BODY + overlap + "结论很短。", c]


def cache_key(raw: str) -> str:
    return hashlib.sha1(("kbc-zh-v1\n" + raw).encode("utf-8")).hexdigest()


def test_clean_cache_roundtrip(tmp_path):
    export = tmp_path / "kb.jsonl"
    stitch = load("03_stitch_broken_tables.py", "stitch_broken_tables", export)
    prep = load("05_prepare_kb_chunks.py", "prepare_kb_chunks", export)
    raw_a, raw_b = "甲" + BODY, "乙" + BODY
    Path(str(export) + ".clean_cache.jsonl").write_text(
        json.dumps({"clean_key": cache_key(raw_a), "cleaned_chunk": "缓存的" + BODY}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    sent = stitch(pd.DataFrame([row(raw_a), row(raw_b)]))
    assert list(sent["raw_chunk"]) == [raw_b]
    sent["cleaned_chunk"] = sent["raw_chunk"]
    out = prep(sent)
    assert list(out["chunk_idx"]) == [0, 1]
    assert out.iloc[0]["kb_text"].startswith("缓存的")
    assert bool(out.iloc[0]["clean_cached"]) is True
    keys = [r["clean_key"] for r in read_jsonl(Path(str(export) + ".clean_cache.jsonl"))]
    assert cache_key(raw_b) in keys


def test_clean_cache_all_hits_still_sends_one(tmp_path):
    export = tmp_path / "kb.jsonl"
    stitch = load("03_stitch_broken_tables.py", "stitch_broken_tables", export)
    raws = ["甲" + BODY, "乙乙" + BODY]
    Path(str(export) + ".clean_cache.jsonl").write_text(
        "".join(json.dumps({"clean_key": cache_key(r), "cleaned_chunk": r}, ensure_ascii=False) + "\n" for r in raws),
        encoding="utf-8",
    )
    sent = stitch(pd.DataFrame([row(r) for r in raws]))
    assert len(sent) == 1


# ---------- quality_gate / keep_body_chunks ----------

def test_quality_gate_drops_classified(tmp_path):
    export = tmp_path / "kb.jsonl"
    gate = load("08_quality_gate.py", "quality_gate", export)
    df = pd.DataFrame([
        {"cleaned_chunk": BODY, "classified_marker": True, "NgramScore": 0.9, "LineDupRatio": 0.0},
        {"cleaned_chunk": BODY, "classified_marker": False, "NgramScore": 0.9, "LineDupRatio": 0.0},
    ])
    out = gate(df)
    assert len(out) == 1
    assert [r["drop_reason"] for r in read_jsonl(Path(str(export) + ".rejects.jsonl"))] == ["classified_marker"]


def test_quality_gate_keeps_equations_with_low_ngram_score():
    gate = load("08_quality_gate.py", "quality_gate")
    eq = "$$ \\varphi_ {\\mathrm{y}} (z) \\cdot \\frac {\\partial y _ {\\mathrm{w}} (z)}{\\partial t} = E _ {\\mathrm{y}} \\cdot \\frac {\\partial^ {2} y _ {\\mathrm{w}} (z)}{\\partial z^2} $$"
    noise = "重复内容重复内容" * 20
    df = pd.DataFrame([
        {"cleaned_chunk": eq, "NgramScore": 0.5, "LineDupRatio": 0.0},
        {"cleaned_chunk": noise, "NgramScore": 0.3, "LineDupRatio": 0.0},
    ])
    assert list(gate(df)["cleaned_chunk"]) == [eq]


def test_keep_references_en(keep_body):
    df = pd.DataFrame({"cleaned_chunk": [
        "这是正文段落，包含足够多的汉字用于通过长度检查。" * 5,
        "References\n[1] Smith 2019\n[2] Jones 2020\n[3] Lee 2021\n[4] Chen 2022",
        "参 考 文 献\n[1] 张三\n[2] 李四\n[3] 王五\n[4] 赵六",
    ]})
    out = keep_body(df)
    assert len(out) == 1
    assert "正文" in out.iloc[0]["cleaned_chunk"]


def test_equations_kept_superscript_lists_dropped(keep_body):
    equation = " ".join(f"$x_{{{i}}}$" for i in range(8)) + " 满足 $\\sum_i x_i = 1$ 与 $\\frac{a}{b}$ 的约束条件。"
    authors = "，".join(f"作者{i}$^{{{i}}}$" for i in range(10))
    out = keep_body(pd.DataFrame({"cleaned_chunk": [equation, authors]}))
    assert list(out["cleaned_chunk"]) == [equation]


# ---------- export_kb_corpus ----------

def distinct_text(n=30, tweak=False):
    parts = [f"第{i}号样品在{i * 7}摄氏度下的测量结果记录为{i * 13}单位。" for i in range(n)]
    if tweak:
        parts[5] = parts[5].replace("测量", "测定")
    return "".join(parts)


def export_rec(text, source, doc_type, kb_id, run_id="r"):
    return {"kb_text": text, "source": source, "doc_type": doc_type, "kb_id": kb_id, "run_id": run_id}


def test_export_exact_and_near_dedupe(tmp_path):
    export = tmp_path / "kb.jsonl"
    fn = load("10_export_kb_corpus.py", "export_kb_corpus", export)
    text = distinct_text()
    df = pd.DataFrame([
        export_rec(text, "a.pdf", "cnki", "1"),
        export_rec(text.replace("。", "。 "), "b.pdf", "pdf", "2"),
        export_rec(distinct_text(tweak=True), "c.pdf", "pdf", "3"),
        export_rec(BODY, "d.pdf", "pdf", "4"),
    ])
    out = fn(df)
    lines = read_jsonl(export)
    assert sorted(r["kb_id"] for r in lines) == ["1", "4"]
    assert int(out.iloc[0]["dedupe_dropped"]) == 2
    assert all(r["simhash"] and r["text_hash"] for r in lines)
    assert lines[0]["pipeline_version"].startswith("kb-clean-2.2")


def test_export_markup_does_not_cause_false_near_dupes(tmp_path):
    export = tmp_path / "kb.jsonl"
    fn = load("10_export_kb_corpus.py", "export_kb_corpus", export)

    def soup(words):
        return "".join(f"{w[:2]}<sub>{w[2:]}</sub> " for w in words)

    a = soup(("development computer simulation plutonium stripping reduction model " * 3).split())
    b = soup(("universe cosmology hubble constant measurement uncertainty galaxy " * 3).split())
    fn(pd.DataFrame([export_rec(a, "a.pdf", "pdf", "1"), export_rec(b, "b.pdf", "pdf", "2")]))
    assert len(read_jsonl(export)) == 2


def test_export_writes_strict_json(tmp_path):
    export = tmp_path / "kb.jsonl"
    fn = load("10_export_kb_corpus.py", "export_kb_corpus", export)
    df = pd.DataFrame([export_rec(BODY, "x.pdf", "pdf", "x1")])
    df["page_start"] = pd.array([None], dtype="Int64")
    df["NgramScore"] = float("nan")
    fn(df)
    line = export.read_text(encoding="utf-8").strip()
    assert "NaN" not in line
    rec = json.loads(line)
    assert rec["page_start"] is None and rec["NgramScore"] is None


def test_export_dedupes_against_existing_and_prefers_cnki(tmp_path):
    export = tmp_path / "kb.jsonl"
    fn = load("10_export_kb_corpus.py", "export_kb_corpus", export)
    other = "".join(f"另一篇文献第{i}段讨论反应堆冷却剂系统第{i * 3}号回路的设计参数。" for i in range(20))
    fn(pd.DataFrame([
        export_rec(distinct_text(), "w.md", "wechat", "w1", "r1"),
        export_rec(other, "x.pdf", "pdf", "x1", "r1"),
    ]))

    fn(pd.DataFrame([export_rec(other.replace("设计", "设计"), "p.pdf", "pdf", "p1", "r2")]))
    assert sorted(r["kb_id"] for r in read_jsonl(export)) == ["w1", "x1"]
    log = read_jsonl(Path(str(export) + ".runlog.jsonl"))[-1]
    assert log["dedupe"]["against_existing"] == 1

    fn(pd.DataFrame([export_rec(distinct_text(tweak=True), "c.pdf", "cnki", "c1", "r3")]))
    assert sorted(r["kb_id"] for r in read_jsonl(export)) == ["c1", "x1"]
    log = read_jsonl(Path(str(export) + ".runlog.jsonl"))[-1]
    assert log["dedupe"]["replaced_existing"] == 1


def test_export_removes_gate_rejected_documents(tmp_path):
    export = tmp_path / "kb.jsonl"
    fn = load("10_export_kb_corpus.py", "export_kb_corpus", export)
    fn(pd.DataFrame([export_rec(BODY, "x.pdf", "pdf", "x1", "r1")]))
    Path(str(export) + ".doc_rejects.jsonl").write_text(
        json.dumps({"run_id": "r2", "source": "x.pdf", "reason": "non_article"}) + "\n", encoding="utf-8"
    )
    fn(pd.DataFrame([export_rec(distinct_text(), "y.pdf", "pdf", "y1", "r2")]))
    assert [r["kb_id"] for r in read_jsonl(export)] == ["y1"]


def test_export_refreshes_reprocessed_document(tmp_path):
    export = tmp_path / "kb.jsonl"
    fn = load("10_export_kb_corpus.py", "export_kb_corpus", export)
    fn(pd.DataFrame([export_rec(BODY, "x.pdf", "pdf", "old", "r1")]))
    fn(pd.DataFrame([export_rec(BODY + "修订。", "x.pdf", "pdf", "new", "r2")]))
    assert [r["kb_id"] for r in read_jsonl(export)] == ["new"]


# ---------- eval scripts ----------

def run_script(*args) -> dict:
    res = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, encoding="utf-8", cwd=SCRIPTS)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_eval_set_score_and_compare(tmp_path):
    export = tmp_path / "kb.jsonl"
    kept = [{"kb_id": f"k{i}", "source": f"s{i}.pdf", "chunk_idx": 0, "kb_text": f"保留文本{i}" + BODY,
             "clean_status": "ok", "clean_fallback": False, "block_type": "text"} for i in range(3)]
    export.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept), encoding="utf-8")
    rejects = [{"source": "d.pdf", "chunk_idx": 1, "drop_reason": "too_short", "cleaned_chunk": "短块"}]
    Path(str(export) + ".rejects.jsonl").write_text(json.dumps(rejects[0], ensure_ascii=False) + "\n", encoding="utf-8")

    gold = tmp_path / "gold.jsonl"
    summary = run_script(SCRIPTS / "build_eval_set.py", "--export", export, "--out", gold, "--per-stratum", 5)
    assert summary["added"] == {"drop:too_short": 1, "kept:ok": 3}
    assert run_script(SCRIPTS / "build_eval_set.py", "--export", export, "--out", gold)["total"] == 4

    items = read_jsonl(gold)
    for item in items:
        item["label"] = "drop" if item["source"] in ("d.pdf", "s0.pdf") else "keep"
    gold.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
    score = run_script(SCRIPTS / "eval_offline.py", "score", "--gold", gold, "--export", export)
    assert score["matched"] == 4
    assert score["drop_precision"] == 1.0 and score["drop_recall"] == 0.5

    new = tmp_path / "new.jsonl"
    new.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept[1:]), encoding="utf-8")
    diff = run_script(SCRIPTS / "eval_offline.py", "compare", "--old", export, "--new", new)
    assert diff["kb_id_removed"] == 1 and diff["sources_only_in_old"] == ["s0.pdf"]
