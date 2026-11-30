def keep_body_chunks(df):
    """Drop bibliography / formula-noise chunks; keep body text. Drops are logged."""
    import json
    import re
    from pathlib import Path

    EXPORT_PATH = r"{{KB_EXPORT_PATH}}"

    if df is None or getattr(df, "empty", True) or "cleaned_chunk" not in df.columns:
        return df

    # Leading bibliography headings (CN / EN / spaced variants)
    refs_head_re = re.compile(
        r"^\s*(?:"
        r"参\s*考\s*文\s*献"
        r"|引\s*用\s*文\s*献"
        r"|参考书目"
        r"|References?"
        r"|Bibliograph(?:y|ies)"
        r"|Works\s+Cited"
        r"|Literature\s+Cited"
        r")\s*[:：]?\s*$",
        re.I | re.M,
    )
    refs_inline_re = re.compile(
        r"^\s*(?:"
        r"参\s*考\s*文\s*献"
        r"|References?"
        r"|Bibliograph(?:y|ies)"
        r")\s*[:：]",
        re.I,
    )

    def is_refs_chunk(t):
        head = t[:200]
        if refs_head_re.search(head):
            return True
        first = t.lstrip().splitlines()[0] if t.lstrip() else ""
        if refs_inline_re.match(first):
            return True
        # Dense citation list without a heading
        cites = len(re.findall(r"\[\d+\]", t))
        if cites >= 4 and len(t) < 700:
            return True
        # Numbered ref lines: "1. Author..." density
        num_lines = sum(1 for line in t.splitlines() if re.match(r"^\s*\[\d+\]|\s*\d+\.\s+\S", line))
        if num_lines >= 5 and cites >= 2 and len(t) < 1200:
            return True
        return False

    equation_re = re.compile(r"=|\\(frac|sum|int|sqrt|partial|nabla|cdot|times|approx|leq|geq)\b")

    def is_formula_noise(t):
        # Author/affiliation superscript lists are noise; real equations are knowledge
        if t.count("$^{") >= 6 and len(t) < 450 and not equation_re.search(t):
            return True
        if (
            t.count("$") >= 12
            and len(re.findall(r"[\u4e00-\u9fff]", t)) < 20
            and len(t) < 500
            and not equation_re.search(t)
        ):
            return True
        if re.match(r"^[\s,A-Za-z\-\.]+\$\{\^", t) and len(t) < 350:
            return True
        return False

    def drop_reason(text):
        t = str(text or "").strip()
        if len(t) < 80:
            return "too_short"
        if is_refs_chunk(t):
            return "bibliography"
        if is_formula_noise(t):
            return "formula_noise"
        return ""

    reasons = df["cleaned_chunk"].map(drop_reason)
    dropped = df.loc[reasons != ""].assign(drop_reason=reasons[reasons != ""])

    if "{{" not in EXPORT_PATH and len(dropped):
        keep_cols = [c for c in (
            "run_id", "source", "chunk_idx", "drop_reason", "cleaned_chunk",
        ) if c in dropped.columns]
        with Path(EXPORT_PATH + ".rejects.jsonl").open("a", encoding="utf-8") as f:
            for rec in dropped.loc[:, keep_cols].to_dict(orient="records"):
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    if "{{" not in EXPORT_PATH:
        run_id = str(df["run_id"].iloc[0]) if "run_id" in df.columns else ""
        with Path(EXPORT_PATH + ".runlog.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "run_id": run_id,
                "step": "keep_body_chunks",
                "chunks_in": int(len(df)),
                "kept": int((reasons == "").sum()),
                "dropped": dropped["drop_reason"].value_counts().to_dict() if len(dropped) else {},
            }, ensure_ascii=False) + "\n")
    return df.loc[reasons == ""].reset_index(drop=True)
