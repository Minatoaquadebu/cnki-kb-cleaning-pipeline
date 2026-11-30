def assemble_figure_blocks(df):
    """Quality-check descriptions, build KB blocks, merge into export by figure_id."""
    import json
    import re
    import unicodedata
    from pathlib import Path

    EXPORT_PATH = r"{{FIGURE_EXPORT_PATH}}"
    PIPELINE_VERSION = "kb-figure-2.0.0"
    MIN_DESC_CHARS = 30

    if df is None:
        return df
    out = df.copy()
    if "vqa_input" in out.columns:
        out = out.drop(columns=["vqa_input"])
    if getattr(out, "empty", True):
        out["figure_exported"] = False
        return out

    refusal_re = re.compile(
        r"(无法(查看|识别|看到|访问)|看不到(图|图片|图像)|没有(提供|收到)(图|图片|图像)|"
        r"I\s*(can(?:no|')t|am unable to)\s*(see|view)|as an AI)",
        re.I,
    )
    num_re = re.compile(r"\d+(?:\.\d+)?")

    def plain(text):
        t = str(text or "")
        m = re.search(r"<answer>(.*?)</answer>", t, re.S)
        if m:
            t = m.group(1)
        t = re.sub(r"<think>.*?</think>", "", t, flags=re.S)
        t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
        t = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", t, flags=re.M)
        t = re.sub(r"\*\*(.*?)\*\*", r"\1", t)
        t = re.sub(r"\s*\n\s*", "", t)
        return unicodedata.normalize("NFKC", t).strip()

    def nums(text):
        return {n.rstrip("0").rstrip(".") if "." in n else n for n in num_re.findall(unicodedata.normalize("NFKC", str(text or "")))}

    def col(name):
        return out[name] if name in out.columns else [""] * len(out)

    descs, oks, reasons, invented, blocks = [], [], [], [], []
    for label, caption, caption_en, legend, mentions, desc_raw, image_path in zip(
        col("figure_label"), col("caption"), col("caption_en"), col("legend"),
        col("body_mentions"), col("figure_description"), col("image_path"),
    ):
        desc = plain(desc_raw)
        reason = ""
        if not desc:
            reason = "empty"
        elif refusal_re.search(desc):
            reason = "refusal"
        elif len(desc) < MIN_DESC_CHARS:
            reason = "too_short"
        allowed = nums(caption) | nums(caption_en) | nums(legend) | nums(mentions) | nums(label)
        new = sorted(nums(desc) - allowed)
        descs.append(desc)
        oks.append(reason == "")
        reasons.append(reason)
        invented.append(",".join(new))
        lines = ["[%s]" % (str(label or "").strip() or "插图")]
        lines.append("图注：%s" % (str(caption or "").strip() or "（无）"))
        if str(legend or "").strip():
            lines.append("图例：%s" % str(legend).strip())
        lines.append("图像说明：%s" % (desc or "（模型未返回说明）"))
        lines.append("原图：%s" % str(image_path or "").strip())
        blocks.append("\n".join(lines))

    out["figure_description"] = descs
    out["desc_ok"] = oks
    out["desc_fail_reason"] = reasons
    out["invented_numbers"] = invented
    out["figure_block"] = blocks
    out["kb_text"] = blocks
    out["block_type"] = "figure"
    out["kb_id"] = col("figure_id")
    out["pipeline_version"] = PIPELINE_VERSION

    keep = [c for c in (
        "kb_id", "figure_id", "block_type", "source", "kind", "doc_type", "year", "title",
        "text_path", "image_path", "image_sha1", "figure_label", "figure_kind",
        "caption", "caption_en", "legend", "body_mentions", "figure_description",
        "desc_ok", "desc_fail_reason", "invented_numbers", "figure_block", "kb_text",
        "pipeline_version",
    ) if c in out.columns]

    path = Path(EXPORT_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            key = rec.get("figure_id") or rec.get("image_path")
            if key:
                merged[key] = rec
    for rec in out.loc[:, keep].to_dict(orient="records"):
        key = rec.get("figure_id") or rec.get("image_path")
        old = merged.get(key)
        # Never replace a good description with a failed retry
        if old and old.get("desc_ok") and not rec.get("desc_ok"):
            continue
        merged[key] = rec
    with path.open("w", encoding="utf-8") as f:
        for rec in merged.values():
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    extract_stats = {}
    stats_path = Path(EXPORT_PATH + ".extract_stats.json")
    if stats_path.is_file():
        try:
            extract_stats = json.loads(stats_path.read_text(encoding="utf-8"))
        except Exception:
            extract_stats = {}
    report = {
        "pipeline_version": PIPELINE_VERSION,
        "export_path": str(path),
        "extract": extract_stats,
        "described_this_run": int(len(out)),
        "desc_ok": int(sum(oks)),
        "desc_failed": {r: reasons.count(r) for r in sorted(set(reasons)) if r},
        "with_invented_numbers": int(sum(1 for x in invented if x)),
        "export_total_rows": len(merged),
        "export_desc_ok_total": sum(1 for r in merged.values() if r.get("desc_ok")),
    }
    Path(EXPORT_PATH + ".report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    out["figure_exported"] = True
    out["figure_export_path"] = str(path)
    out["export_total_rows"] = len(merged)
    return out
