def quality_gate(df):
    """Drop low-quality chunks with an explicit reason; dropped rows go to a rejects file.

    Same rules as the former GeneralFilter step, evaluated in order; the first
    failing rule is the recorded reason.
    """
    import json
    import re
    from pathlib import Path

    EXPORT_PATH = r"{{KB_EXPORT_PATH}}"
    MIN_CHARS = 80
    MIN_NGRAM_SCORE = 0.65
    MAX_LINE_DUP = 0.4

    if df is None or getattr(df, "empty", True):
        return df
    out = df.copy()

    def col(name, default):
        return out[name] if name in out.columns else [default] * len(out)

    def reason(text, ngram, linedup, severe, classified):
        t = str(text if text is not None else "")
        low = t.lower()
        if bool(classified):
            return "classified_marker"
        if len(t.strip()) < MIN_CHARS:
            return "too_short"
        if "/*...*/" in t:
            return "elided_content"
        if low.lstrip().startswith(("td>", "/td>", "tr>", "/tr>")):
            return "table_fragment"
        if low.count("<table") > low.count("</table"):
            return "unclosed_table"
        # LaTeX (\mathrm{...} _ {...}) repeats by nature; equations are not boilerplate
        latex_heavy = len(re.findall(r"\\[A-Za-z]+", t)) >= 6
        if not latex_heavy and ngram is not None and ngram == ngram and float(ngram) < MIN_NGRAM_SCORE:
            return "repetitive_ngrams"
        if linedup is not None and linedup == linedup and float(linedup) > MAX_LINE_DUP:
            return "duplicate_lines"
        if bool(severe):
            return "invented_numbers"
        return ""

    reasons = [
        reason(t, n, l, s, k)
        for t, n, l, s, k in zip(
            col("cleaned_chunk", ""),
            col("NgramScore", None),
            col("LineDupRatio", None),
            col("fidelity_severe", False),
            col("classified_marker", False),
        )
    ]
    out["drop_reason"] = reasons
    dropped = out.loc[out["drop_reason"] != ""]
    kept = out.loc[out["drop_reason"] == ""].drop(columns=["drop_reason"])

    if "{{" not in EXPORT_PATH:
        rejects_path = Path(EXPORT_PATH + ".rejects.jsonl")
        rejects_path.parent.mkdir(parents=True, exist_ok=True)
        keep_cols = [c for c in (
            "run_id", "source", "chunk_idx", "drop_reason", "clean_status",
            "invented_numbers", "NgramScore", "LineDupRatio", "cleaned_chunk", "raw_chunk",
        ) if c in dropped.columns]
        dropped.loc[:, keep_cols].to_json(rejects_path, orient="records", lines=True, force_ascii=False)
        run_id = str(out["run_id"].iloc[0]) if "run_id" in out.columns else ""
        with Path(EXPORT_PATH + ".runlog.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "run_id": run_id,
                "step": "quality_gate",
                "chunks_in": int(len(out)),
                "kept": int(len(kept)),
                "dropped": dropped["drop_reason"].value_counts().to_dict(),
            }, ensure_ascii=False) + "\n")
    return kept.reset_index(drop=True)
