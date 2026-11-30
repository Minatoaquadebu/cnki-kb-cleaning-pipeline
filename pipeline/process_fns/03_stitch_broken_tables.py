def stitch_broken_tables(df):
    """Document gate + table stitching + clean-cache hold-back, right before the LLM cleaner.

    1. Document gate: whole documents that are empty/garbled/fragmented parses,
       non-article items (目录、征稿、启事…) or carry classification markers are
       removed before any LLM cost; reasons go to <export>.doc_rejects.jsonl.
    2. Merge chunks that split an HTML table.
    3. Chunks whose raw text is in the clean cache are stashed and removed here;
       prepare_kb_chunks puts them back. Stamps run_id / chunk_idx.
    """
    import hashlib
    import json
    import re
    import time
    from pathlib import Path
    import pandas as pd

    EXPORT_PATH = r"{{KB_EXPORT_PATH}}"
    CLEAN_CACHE_VERSION = "kbc-zh-v1"
    USE_CLEAN_CACHE = True
    MIN_DOC_CHARS = 300
    MAX_GARBLE_RATIO = 0.25
    MAX_SHORT_LINE_RATIO = 0.4
    MIN_CHUNK_CHARS = 120
    MAX_MERGED_CHARS = 2000

    if df is None or getattr(df, "empty", True) or "raw_chunk" not in df.columns:
        return df

    has_export = "{{" not in EXPORT_PATH
    run_id = time.strftime("%Y%m%d-%H%M%S")

    non_article_re = re.compile(
        r"(目\s*次|目\s*录|征\s*稿|征\s*文|稿\s*约|投稿须知|启\s*事|会议通知|简\s*讯|"
        r"更\s*正|勘\s*误|编委会|广\s*告|订阅|Contents)"
    )
    article_cue_re = re.compile(r"(摘\s*要|Abstract|关键词|Key\s*words|引\s*言|参考文献)", re.I)
    classified_re = re.compile(
        r"((密\s*级|保密等级)\s*[:：]?\s*(秘密|机密|绝密|内部)"
        r"|(秘密|机密|绝密)\s*★"
        r"|内部资料[，,\s]*注意保密|注意保密)"
    )
    ok_char_re = re.compile(
        r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9\s"
        r"，。、；：？！“”‘’（）《》【】—…·,.;:?!'\"()\[\]{}<>/\\|_+\-=*%#&@$^~`"
        r"\u00a0-\u00ff\u0370-\u03ff\u2010-\u2027\u2030-\u205e\u2100-\u23ff\u2460-\u24ff"
        r"\u25a0-\u25ff\u3000-\u303f\uff00-\uffef]"
    )
    noise_re = re.compile(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>|\$[^$]*\$")

    def doc_kind(source):
        s = str(source or "")
        return "wechat" if ("官微" in s or "官网" in s or "wechat" in s.lower()) else "paper"

    def gate(text_path, source):
        p = Path(str(text_path or ""))
        if not str(text_path or "") or not p.is_file():
            return "", {}
        md = p.read_text(encoding="utf-8", errors="ignore")
        visible = re.sub(r"\s+", "", noise_re.sub("", md))
        stats = {"visible_chars": len(visible)}
        if len(visible) < MIN_DOC_CHARS:
            return "empty_parse", stats
        bad = sum(1 for ch in visible if not ok_char_re.match(ch)) + visible.count("\ufffd") * 5
        stats["garble_ratio"] = round(bad / float(len(visible)), 3)
        if stats["garble_ratio"] > MAX_GARBLE_RATIO:
            return "garbled_parse", stats
        lines = [ln.strip() for ln in md.splitlines() if ln.strip()]
        if len(lines) >= 50:
            short = sum(1 for ln in lines if len(ln) <= 2)
            stats["short_line_ratio"] = round(short / float(len(lines)), 3)
            if stats["short_line_ratio"] > MAX_SHORT_LINE_RATIO:
                return "fragmented_parse", stats
        if classified_re.search(md[:3000]):
            return "classified_marker", stats
        if doc_kind(source) == "paper":
            head = Path(str(source or "")).stem + "\n" + md[:800]
            if non_article_re.search(head) and not article_cue_re.search(md[:3000]) and len(visible) < 8000:
                return "non_article", stats
        return "", stats

    key_col = "text_path" if "text_path" in df.columns else "source"
    rejected_docs = []
    reject_keys = set()
    for key, group in df.groupby(key_col, sort=False):
        source = group["source"].iloc[0] if "source" in group.columns else ""
        text_path = group["text_path"].iloc[0] if "text_path" in group.columns else ""
        reason, stats = gate(text_path, source)
        if reason:
            reject_keys.add(key)
            rejected_docs.append({
                "run_id": run_id, "source": source, "text_path": text_path,
                "reason": reason, "chunks": int(len(group)), **stats,
            })
    gated = df.loc[~df[key_col].isin(reject_keys)] if reject_keys else df

    def broken(text):
        t = str(text or "")
        low = t.lower()
        s = t.lstrip().lower()
        if low.count("<table") > low.count("</table"):
            return True
        return s.startswith(("td>", "/td>", "tr>", "/tr>", "</td", "</tr", "th>", "/th>"))

    def too_short(text):
        return len(re.sub(r"\s+|<[^>]*>", "", str(text or ""))) < MIN_CHUNK_CHARS

    def join(prev, text):
        # Consecutive chunks overlap; drop the repeated head of the second one
        for k in range(min(len(prev), len(text), 800), 19, -1):
            if prev.endswith(text[:k]):
                return prev + text[k:]
        return prev + "\n" + text

    out = []
    buf = None
    for rec in gated.to_dict(orient="records"):
        text = str(rec.get("raw_chunk") or "")
        if buf is None:
            buf = rec
            continue
        prev = str(buf.get("raw_chunk") or "")
        same = buf.get("source") == rec.get("source")
        table = (broken(prev) or broken(text)) and len(prev) + len(text) < 12000
        short = (too_short(prev) or too_short(text)) and len(prev) + len(text) < MAX_MERGED_CHARS
        if same and (table or short):
            merged = dict(buf)
            merged["raw_chunk"] = join(prev, text)
            buf = merged
        else:
            out.append(buf)
            buf = rec
    if buf is not None:
        out.append(buf)
    result = pd.DataFrame(out, columns=list(df.columns)) if out else pd.DataFrame(columns=list(df.columns))

    result["run_id"] = run_id
    result["chunk_idx"] = range(len(result))
    result["clean_key"] = result["raw_chunk"].fillna("").map(
        lambda t: hashlib.sha1((CLEAN_CACHE_VERSION + "\n" + str(t)).encode("utf-8", "ignore")).hexdigest()
    )

    cache = {}
    if has_export and USE_CLEAN_CACHE:
        cache_path = Path(EXPORT_PATH + ".clean_cache.jsonl")
        if cache_path.is_file():
            for line in cache_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("clean_key") and rec.get("cleaned_chunk"):
                    cache[rec["clean_key"]] = rec["cleaned_chunk"]

    hit = result["clean_key"].isin(cache.keys()) if cache else pd.Series(False, index=result.index)
    # KBCTextCleaner rejects an empty frame, so always send at least one chunk
    if len(result) and bool(hit.all()):
        hit.iloc[int(result["raw_chunk"].fillna("").str.len().values.argmin())] = False

    stashed = result.loc[hit].copy()
    if len(stashed):
        stashed["cleaned_chunk"] = stashed["clean_key"].map(cache)
        stashed["clean_cached"] = True
    if has_export:
        base = Path(EXPORT_PATH)
        base.parent.mkdir(parents=True, exist_ok=True)
        stashed.to_json(EXPORT_PATH + ".clean_stash.jsonl", orient="records", lines=True, force_ascii=False)
        with open(EXPORT_PATH + ".doc_rejects.jsonl", "w", encoding="utf-8") as f:
            for rec in rejected_docs:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        reasons = {}
        for rec in rejected_docs:
            reasons[rec["reason"]] = reasons.get(rec["reason"], 0) + 1
        with open(EXPORT_PATH + ".runlog.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "run_id": run_id,
                "step": "stitch_broken_tables",
                "documents_in": int(df[key_col].nunique()),
                "documents_rejected": reasons,
                "chunks_in": int(len(df)),
                "chunks_after_gate_and_stitch": int(len(result)),
                "clean_cache_hits": int(len(stashed)),
                "sent_to_cleaner": int(len(result) - len(stashed)),
            }, ensure_ascii=False) + "\n")
    # Never hand the cleaner an empty frame: keep one chunk even if every document was rejected
    if not len(result) and len(df):
        return df.head(1).assign(run_id=run_id, chunk_idx=0, clean_key="", gate_placeholder=True).reset_index(drop=True)
    return result.loc[~hit].reset_index(drop=True)
