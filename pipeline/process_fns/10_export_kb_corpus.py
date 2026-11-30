def export_kb_corpus(df):
    """Dedupe against this run and the existing export, merge, write report.

    - exact (full normalized text) and near (64-bit SimHash, Hamming <= 3) duplicates
      are detected within the run AND against records already in the export
    - a CNKI chunk may replace a near-duplicate from another source type; otherwise
      the record already in the export wins
    - documents re-cleaned in this run replace all their previous chunks; documents
      rejected by the document gate are removed from the export
    """
    import hashlib
    import json
    import re
    from pathlib import Path

    PIPELINE_VERSION = "kb-clean-2.2.1"
    EXPORT_PATH = r"{{KB_EXPORT_PATH}}"
    MAX_HAMMING = 3
    BANDS = 4

    if df is None:
        return df
    out = df.copy()
    if getattr(out, "empty", True):
        out["kb_exported"] = False
        out["kb_export_path"] = ""
        out["dedupe_dropped"] = 0
        return out
    if "kb_text" not in out.columns:
        out["kb_text"] = out["cleaned_chunk"] if "cleaned_chunk" in out.columns else ""

    def norm_text(t):
        # Markup (<sub>/<sup> soup from MinerU, image links) would dominate the n-grams
        t = re.sub(r"!\[[^\]]*\]\([^)]*\)|\[Image:[^\]]*\]|<[^>]*>", "", str(t or ""))
        return re.sub(r"\s+", "", t.lower())

    def text_hash(t):
        n = norm_text(t)
        return hashlib.sha1(n.encode("utf-8", "ignore")).hexdigest() if n else ""

    def simhash64(text, n=3):
        s = norm_text(text)
        if not s:
            return 0
        if len(s) < n:
            s = s + ("#" * (n - len(s)))
        bits = [0] * 64
        for i in range(len(s) - n + 1):
            h = int(hashlib.md5(s[i:i + n].encode("utf-8", "ignore")).hexdigest()[:16], 16)
            for b in range(64):
                bits[b] += 1 if (h >> b) & 1 else -1
        return sum(1 << b for b in range(64) if bits[b] > 0)

    def bands(h):
        width = 64 // BANDS
        return [(i, (h >> (i * width)) & ((1 << width) - 1)) for i in range(BANDS)]

    def rank(doc_type):
        return 0 if str(doc_type) == "cnki" else 1

    def plain(x):
        if x is None or isinstance(x, (str, bool, int)):
            return x
        if hasattr(x, "item"):
            x = x.item()
        if isinstance(x, float):
            return None if x != x else x
        if isinstance(x, (list, dict)):
            return x
        return None if str(x) in ("<NA>", "NaT", "nan") else str(x)

    def to_json(rec):
        return json.dumps({k: plain(v) for k, v in rec.items()}, ensure_ascii=False)

    path = Path(EXPORT_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    run_id = str(out["run_id"].iloc[0]) if "run_id" in out.columns else ""

    existing = {}
    if path.is_file() and path.stat().st_size > 0:
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                kid = str(rec.get("kb_id") or "")
                if kid:
                    existing[kid] = rec

    refreshed = {str(s) for s in out.get("source", []) if str(s)}
    gate_rejected = set()
    doc_rejects = Path(EXPORT_PATH + ".doc_rejects.jsonl")
    if doc_rejects.is_file():
        for line in doc_rejects.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if not run_id or rec.get("run_id") == run_id:
                gate_rejected.add(str(rec.get("source") or ""))
    gate_rejected.discard("")
    removed_rejected = sum(1 for r in existing.values() if str(r.get("source") or "") in gate_rejected)
    existing = {
        k: r for k, r in existing.items()
        if str(r.get("source") or "") not in refreshed | gate_rejected
    }

    # Index of what is already kept: exact hash and SimHash bands
    exact_index, band_index, sims = {}, {}, {}

    def add_to_index(key, rec):
        th = rec.get("text_hash") or text_hash(rec.get("kb_text"))
        sh = int(rec["simhash"], 16) if rec.get("simhash") else simhash64(rec.get("kb_text"))
        rec["text_hash"], rec["simhash"] = th, "%016x" % sh
        if th:
            exact_index[th] = key
        sims[key] = sh
        for b in bands(sh):
            band_index.setdefault(b, set()).add(key)

    def find_dup(th, sh):
        if th and th in exact_index and exact_index[th] in kept:
            return exact_index[th]
        for b in bands(sh):
            for key in band_index.get(b, ()):
                if key in kept and bin(sims[key] ^ sh).count("1") <= MAX_HAMMING:
                    return key
        return None

    kept = dict(existing)
    for key, rec in kept.items():
        add_to_index(key, rec)

    cols = [c for c in (
        "kb_id", "block_type", "source", "kind", "doc_type", "year", "doc_date", "title",
        "author", "journal", "volume", "issue", "doi", "abstract", "keywords",
        "section_path", "page_start", "page_end", "context_header", "embed_text",
        "glossary_terms", "figure_refs", "text_path", "kb_text", "NgramScore", "LineDupRatio",
        "fidelity_ok", "fidelity_severe", "invented_numbers", "invented_number_count",
        "clean_status", "clean_fallback", "clean_cached", "pii_masked", "chunk_idx", "run_id",
        "pipeline_version", "parser",
    ) if c in out.columns]
    records = out.loc[:, cols].to_dict(orient="records")
    order = sorted(range(len(records)), key=lambda i: (rank(records[i].get("doc_type")), i))

    stats = {"within_run": 0, "against_existing": 0, "replaced_existing": 0}
    exported_keys = set()
    for i in order:
        rec = records[i]
        rec["pipeline_version"] = rec.get("pipeline_version") or PIPELINE_VERSION
        rec["prompt_template"] = "KnowledgeCleanerPrompt"
        key = str(rec.get("kb_id") or "")
        if not key or not rec.get("kb_text"):
            continue
        th, sh = text_hash(rec["kb_text"]), simhash64(rec["kb_text"])
        dup = find_dup(th, sh)
        if dup is not None:
            old = kept[dup]
            if dup in exported_keys:
                stats["within_run"] += 1
                continue
            if rank(rec.get("doc_type")) < rank(old.get("doc_type")):
                del kept[dup]
                stats["replaced_existing"] += 1
            else:
                stats["against_existing"] += 1
                continue
        rec["text_hash"], rec["simhash"] = th, "%016x" % sh
        kept[key] = rec
        exported_keys.add(key)
        add_to_index(key, rec)

    with path.open("w", encoding="utf-8") as f:
        for rec in kept.values():
            f.write(to_json(rec) + "\n")

    dropped = stats["within_run"] + stats["against_existing"]
    log_path = Path(EXPORT_PATH + ".runlog.jsonl")
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "run_id": run_id,
            "step": "export_kb_corpus",
            "chunks_in": len(records),
            "dedupe": stats,
            "exported_this_run": len(exported_keys),
            "documents_refreshed": len(refreshed),
            "documents_removed_by_gate": len(gate_rejected),
            "old_chunks_removed_by_gate": removed_rejected,
            "export_total_rows": len(kept),
        }, ensure_ascii=False) + "\n")
    steps = []
    if run_id:
        for line in log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("run_id") == run_id:
                steps.append(rec)
    report = {
        "run_id": run_id,
        "pipeline_version": PIPELINE_VERSION,
        "export_path": str(path),
        "rejects_path": EXPORT_PATH + ".rejects.jsonl",
        "doc_rejects_path": EXPORT_PATH + ".doc_rejects.jsonl",
        "steps": steps,
    }
    Path(EXPORT_PATH + ".report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    out = out.loc[out["kb_id"].astype(str).isin(exported_keys)].reset_index(drop=True)
    out["kb_exported"] = True
    out["kb_export_path"] = str(path)
    out["dedupe_dropped"] = dropped
    out["export_total_rows"] = len(kept)
    return out
