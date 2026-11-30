def prepare_kb_chunks(df):
    """Turn cleaned chunks into knowledge-base records.

    - caches fresh cleanings and restores chunks stashed by stitch_broken_tables
    - fidelity checks (failed / truncated / drifted / negation loss / term loss);
      a failing chunk falls back to its raw text and is flagged
    - table → Markdown, carried-over table headers and 表N captions across chunks
    - encoding repair, header/footer and WeChat boilerplate removal
    - PII masking (phone / e-mail / ID number) and classification-marker flag
    - document metadata, section path and page range from MinerU output
    - glossary terms for retrieval (text itself is not rewritten)
    """
    import bisect
    import hashlib
    import json
    import re
    import unicodedata
    from pathlib import Path
    import pandas as pd

    PIPELINE_VERSION = "kb-clean-2.2.1"
    PARSER_ID = "mineru+kbc"
    EXPORT_PATH = r"{{KB_EXPORT_PATH}}"
    GLOSSARY_JSON = r"""{{GLOSSARY_JSON}}"""
    MIN_CLEAN_RATIO = 0.35
    MIN_CONTAINMENT = 0.6
    FALLBACK_STATUSES = ("failed", "prompt_leak", "truncated", "drifted", "negation_loss", "term_loss")

    if df is None:
        return df
    out = df.copy()
    has_export = "{{" not in EXPORT_PATH
    tag_re = re.compile(r"<[^>]+>")
    img_link_re = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[Image:[^\]]*\]", re.I)

    # ---------- fidelity of the LLM cleaning ----------
    def visible(t):
        return re.sub(r"\s+", "", tag_re.sub("", str(t or "")))

    def gram_text(t):
        t = img_link_re.sub("", tag_re.sub("", str(t or "")))
        t = unicodedata.normalize("NFKC", t)
        return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", t).lower()

    def bigrams(t):
        return {t[i:i + 2] for i in range(len(t) - 1)}

    neg_re = re.compile(r"不|未|无|非|没有|否|禁止|切勿")
    term_re = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z][A-Za-z0-9\-]{1,}|\d+[A-Za-z]+[A-Za-z0-9]*)")
    latex_cmd_re = re.compile(r"\\[A-Za-z]+")
    # The cleaner marks chunk-edge truncation with /*...*/ and sometimes echoes its own instructions
    elision = "/*...*/"
    leak_tail_re = re.compile(r"\n\s*Processing Steps:\s*\n\s*1\.\s*\[Tag Analysis\][\s\S]*$")
    leak_re = re.compile(r"Processing Steps:|\[Tag Analysis\]|\[Reference Extraction\]|\[Final Output\]")

    def sanitize(cleaned, raw):
        if not isinstance(cleaned, str):
            return cleaned
        c = leak_tail_re.sub("", cleaned)
        if elision in c and elision not in str(raw or ""):
            c = c.replace(elision, "")
        return c.rstrip()

    image_caption_re = re.compile(r"\[Image:\s*([^\]]*)\]", re.I)
    image_ref_re = re.compile(r"!?\[[^\]]*\]\([^)]*\)?|\]?\(?images/[^\s)\]]*\)?|\b[0-9a-f]{16,}\b(?:\.(?:jpg|jpeg|png))?", re.I)

    def term_text(t):
        t = image_caption_re.sub(r" \1 ", tag_re.sub("", str(t or "")))
        t = image_ref_re.sub(" ", t)
        return unicodedata.normalize("NFKC", latex_cmd_re.sub(" ", t))
    html_words = {
        "td", "tr", "th", "table", "tbody", "thead", "sub", "sup", "br", "span", "div",
        "img", "src", "alt", "http", "https", "www", "png", "jpg", "jpeg", "images",
        "colspan", "rowspan", "class", "style", "frac", "mathrm", "left", "right",
    }

    def clean_status(cleaned, raw):
        c = str(cleaned if cleaned is not None else "").strip()
        if not c or c in ("None", "nan", "null"):
            return "failed"
        if leak_re.search(c) and not leak_re.search(str(raw or "")):
            return "prompt_leak"
        raw_len = len(visible(raw))
        c_len = len(visible(c))
        if raw_len >= 200 and c_len < raw_len * MIN_CLEAN_RATIO:
            return "truncated"
        gc, gr = gram_text(c), gram_text(raw)
        bc = bigrams(gc)
        if len(bc) >= 60:
            containment = len(bc & bigrams(gr)) / float(len(bc))
            if containment < MIN_CONTAINMENT:
                return "drifted"
        kept_most = raw_len > 0 and c_len >= raw_len * 0.7
        if kept_most:
            rn, cn = len(neg_re.findall(gr)), len(neg_re.findall(gc))
            if rn >= 3 and cn < rn * 0.6:
                return "negation_loss"
            terms = {t for t in term_re.findall(term_text(raw)) if t.lower() not in html_words}
            # MinerU often glues English words together; the cleaner re-spaces them
            c_compact = re.sub(r"[\s\-^_{}]+", "", term_text(c)).lower()
            if len(terms) >= 5:
                missing = [t for t in terms if re.sub(r"[\-^_{}]", "", t).lower() not in c_compact]
                if len(missing) >= 3 and len(missing) / float(len(terms)) > 0.4:
                    return "term_loss"
        return "ok"

    if "cleaned_chunk" in out.columns and "raw_chunk" in out.columns:
        out["cleaned_chunk"] = [sanitize(c, r) for c, r in zip(out["cleaned_chunk"], out["raw_chunk"])]
        out["clean_status"] = [clean_status(c, r) for c, r in zip(out["cleaned_chunk"], out["raw_chunk"])]
    else:
        out["clean_status"] = "ok"
    if "clean_cached" not in out.columns:
        out["clean_cached"] = False

    if has_export and "clean_key" in out.columns and len(out):
        fresh = out.loc[(out["clean_status"] == "ok") & ~out["clean_cached"].fillna(False).astype(bool)]
        if len(fresh):
            cache_path = Path(EXPORT_PATH + ".clean_cache.jsonl")
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with cache_path.open("a", encoding="utf-8") as f:
                for key, cleaned in zip(fresh["clean_key"], fresh["cleaned_chunk"]):
                    if key:
                        f.write(json.dumps({"clean_key": key, "cleaned_chunk": cleaned}, ensure_ascii=False) + "\n")

    if has_export:
        stash_path = Path(EXPORT_PATH + ".clean_stash.jsonl")
        if stash_path.is_file() and stash_path.stat().st_size > 0:
            try:
                stashed = pd.read_json(stash_path, lines=True)
            except Exception:
                stashed = pd.DataFrame()
            if len(stashed):
                stashed["cleaned_chunk"] = [sanitize(c, r) for c, r in zip(stashed["cleaned_chunk"], stashed["raw_chunk"])]
                stashed["clean_status"] = "ok"
                stashed["clean_cached"] = True
                out = pd.concat([out, stashed], ignore_index=True, sort=False)
            stash_path.unlink()

    if "gate_placeholder" in out.columns:
        out = out.loc[~out["gate_placeholder"].fillna(False).astype(bool)].drop(columns=["gate_placeholder"])
    if getattr(out, "empty", True):
        return out
    if "chunk_idx" in out.columns:
        out = out.sort_values("chunk_idx", kind="stable").reset_index(drop=True)

    fallback = out["clean_status"].isin(FALLBACK_STATUSES)
    out["clean_fallback"] = fallback
    if "raw_chunk" in out.columns:
        out.loc[fallback, "cleaned_chunk"] = out.loc[fallback, "raw_chunk"]

    # ---------- text normalisation ----------
    num_re = re.compile(r"(?<![\w.])\d{1,3}(?:[\s,]\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?")
    table_re = re.compile(r"<table\b.*?</table>", re.I | re.S)
    cell_re = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.I | re.S)
    row_re = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
    doi_re = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+\b", re.I)
    year_in_name_re = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
    date_in_name_re = re.compile(r"(19|20)\d{2}-\d{2}-\d{2}")
    header_footer_re = re.compile(
        r"^(?:第?\s*\d+\s*页|\d+\s*/\s*\d+|page\s*\d+(?:\s*of\s*\d+)?|-\s*\d+\s*-)$", re.I
    )
    running_header_re = re.compile(r"^(中国知网|知网|CNKI|万方|维普|超星|下载|打印|收藏|分享|DOI[:：].*)$", re.I)
    wechat_boiler_re = re.compile(
        r"(关注我们|关注公众号|扫码|扫描二维码|长按(识别)?二维码|识别二维码|阅读原文|点击.{0,8}(关注|蓝字|上方)|"
        r"点个?在看|点赞|分享给|转载请(注明|联系)|欢迎转发|喜欢就|往期(推荐|回顾|精彩)|"
        r"^(来源|编辑|审核|责编|责任编辑|校对|排版|供稿|文字|图片|摄影|撰稿|作者|监制|出品)\s*[:：|丨]"
        r"|^\s*END\s*$)"
    )
    mojibake_map = {
        "â€œ": "“", "â€": "”", "â€˜": "‘", "â€™": "’", "â€”": "—", "â€“": "–",
        "Â·": "·", "Â": "", "Ã—": "×", "ï¼š": "：", "ï¼Œ": "，", "ã€": "、",
    }
    phone_re = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|0\d{2,3}[-－]\d{7,8})(?!\d)")
    email_re = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
    idcard_re = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
    classified_re = re.compile(
        r"((密\s*级|保密等级)\s*[:：]?\s*(秘密|机密|绝密|内部)|(秘密|机密|绝密)\s*★|内部资料[，,\s]*注意保密|注意保密)"
    )

    def table_to_md(table_html):
        grid = []
        for row in row_re.findall(table_html):
            cells = [tag_re.sub("", c).replace("\n", " ").strip() for c in cell_re.findall(row)]
            if cells:
                grid.append(cells)
        if not grid:
            return tag_re.sub("", table_html).strip()
        width = max(len(r) for r in grid)
        for row in grid:
            while len(row) < width:
                row.append("")
        lines = ["| " + " | ".join(grid[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
        for row in grid[1:]:
            lines.append("| " + " | ".join(row) + " |")
        return "\n".join(lines)

    def html_tables_to_md(text):
        t = str(text or "")
        if "<table" not in t.lower():
            return t
        return table_re.sub(lambda m: "\n" + table_to_md(m.group(0)) + "\n", t)

    def fix_encoding(text):
        t = str(text or "")
        for bad, good in mojibake_map.items():
            if bad in t:
                t = t.replace(bad, good)
        t = unicodedata.normalize("NFKC", t)
        t = re.sub(r"(\d)\s*\n\s*(\d)", r"\1\2", t)
        t = re.sub(r"(\d)\.\s*\n\s*(\d)", r"\1.\2", t)
        return t

    def strip_headers_footers(text, wechat):
        kept = []
        for line in str(text or "").splitlines():
            s = line.strip()
            if not s:
                kept.append(line)
                continue
            if header_footer_re.match(s):
                continue
            if running_header_re.match(s) and len(s) < 40:
                continue
            if re.fullmatch(r"\d{1,4}", s) and kept:
                continue
            if wechat and len(s) < 60 and wechat_boiler_re.search(s):
                continue
            kept.append(line)
        return "\n".join(kept)

    def mask_pii(text):
        n = 0
        for pat, token in ((email_re, "[邮箱]"), (idcard_re, "[证件号]"), (phone_re, "[电话]")):
            text, k = pat.subn(token, text)
            n += k
        return text, n

    def normalize_number_token(tok):
        s = str(tok).replace(",", "").replace(" ", "").replace("\u3000", "")
        if not s:
            return ""
        try:
            if "." in s:
                v = float(s)
                if v == int(v) and abs(v) < 1e15:
                    return str(int(v))
                return ("%f" % v).rstrip("0").rstrip(".")
            return str(int(s))
        except Exception:
            return s

    math_span_re = re.compile(r"\$[^$]*\$|\{[\d\s.]+\}")
    spaced_digits_re = re.compile(r"(?<=[\d.])\s+(?=[\d.])")

    def number_set(text):
        # MinerU writes numbers inside formulas digit by digit: "$3 . 7 \times 1 0 ^ { 4 }$", "^ { 9 5 }"
        t = math_span_re.sub(lambda m: spaced_digits_re.sub("", m.group(0)), str(text or ""))
        return {normalize_number_token(m.group(0)) for m in num_re.finditer(t) if normalize_number_token(m.group(0))}

    # ---------- glossary (annotate, never rewrite) ----------
    try:
        glossary = json.loads(GLOSSARY_JSON)
    except Exception:
        glossary = []
    term_matchers = []
    for canonical, variants in glossary:
        pats = []
        for v in [canonical] + list(variants):
            if re.fullmatch(r"[A-Za-z0-9\-]+", v):
                pats.append(r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?![A-Za-z0-9])")
            else:
                pats.append(re.escape(v))
        term_matchers.append((canonical, re.compile("|".join(pats))))

    def glossary_terms(text):
        return ";".join(c for c, pat in term_matchers if pat.search(text))

    # ---------- document metadata / structure ----------
    front_fields = (
        ("author", r"(?:作者|作者姓名|Authors?)\s*[:：]\s*([^\n]{2,80})"),
        ("journal", r"(?:期刊|刊物|刊名|Journal)\s*[:：]\s*([^\n]{2,80})"),
        ("volume", r"(?:第\s*(\d+)\s*卷|Vol\.?\s*(\d+))"),
        ("issue", r"(?:第\s*(\d+)\s*期|No\.?\s*(\d+))"),
        ("abstract", r"(?:摘\s*要|Abstract)\s*[:：]?\s*([^\n]{10,600})"),
        ("keywords", r"(?:关键词|关键字|Key\s*words?)\s*[:：]\s*([^\n]{2,200})"),
        # 文章编号：1000-6931(2020)S0-0240-06 / DOI 10.16207/j.cnki.1009-4490.2017.01.010 / 2019年第3期
        ("year", r"(?:文章编号|编号)\s*[:：]?\s*[\dA-Za-z\-]{4,12}\s*\(\s*(19[5-9]\d|20[0-3]\d)\s*\)"
                 r"|\b10\.\d{4,9}/\S*?[./](19[5-9]\d|20[0-3]\d)[./,\-]"
                 r"|(?<!\d)(19[5-9]\d|20[0-3]\d)\s*年\s*第\s*\d+\s*[卷期]"
                 r"|收稿日期\s*[:：]?\s*(19[5-9]\d|20[0-3]\d)"
                 r"|\(\s*(19[5-9]\d|20[0-3]\d)\s*年\s*\d{1,2}\s*月"
                 r"|\b[A-Z]{3,}(19[5-9]\d|20[0-3]\d)-[A-Z0-9]"),
    )

    def extract_front(text):
        t = fix_encoding(tag_re.sub("", str(text or "")))
        found = {k: "" for k, _ in front_fields}
        found["doi"] = ""
        found["h1"] = ""
        doi_m = doi_re.search(t)
        if doi_m:
            found["doi"] = doi_m.group(0).rstrip(".")
        for key, pat in front_fields:
            m = re.search(pat, t, re.I)
            if m:
                found[key] = next((g for g in m.groups() if g), "").strip()
        h1 = re.search(r"(?m)^#\s+(.{4,120})$", t)
        if h1:
            found["h1"] = h1.group(1).strip()
        return found

    heading_num_re = re.compile(r"^(\d+(?:\.\d+)*)\s*[\u4e00-\u9fffA-Za-z]")
    doc_cache = {}

    def doc_index(text_path):
        """Per-document index, built once: front matter, compact text, headings, page anchors."""
        key = str(text_path or "")
        if key in doc_cache:
            return doc_cache[key]
        idx = {"front": {}, "compact": "", "pos": [], "headings": [], "anchors": []}
        p = Path(key) if key else None
        if p is None or not p.is_file():
            doc_cache[key] = idx
            return idx
        md = p.read_text(encoding="utf-8", errors="ignore")
        idx["front"] = extract_front(md[:5000])
        in_tag = bytearray(len(md))
        for m in tag_re.finditer(md):
            in_tag[m.start():m.end()] = b"\x01" * (m.end() - m.start())
        pos = [i for i, ch in enumerate(md) if not ch.isspace() and not in_tag[i]]
        idx["pos"] = pos
        idx["compact"] = "".join(md[i] for i in pos)
        offset = 0
        for line in md.splitlines(keepends=True):
            s = line.strip()
            if s.startswith("#"):
                title = unicodedata.normalize("NFKC", s.lstrip("#").strip())
                letters = re.findall(r"[A-Za-z]", title)
                english_title = (
                    len(title) > 20
                    and not re.search(r"[\u4e00-\u9fff]", title)
                    and len(letters) >= 10
                    and sum(ch.isupper() for ch in letters) >= 0.8 * len(letters)
                )
                if title and title != idx["front"].get("h1") and not english_title:
                    m = heading_num_re.match(title)
                    level = m.group(1).count(".") + 1 if m else 1
                    idx["headings"].append((offset, level, title[:80]))
            offset += len(line)
        lists = sorted(p.parent.glob("*_content_list.json"))
        if lists:
            try:
                items = json.loads(lists[0].read_text(encoding="utf-8"))
            except Exception:
                items = []
            compact = idx["compact"]
            cursor = 0
            for item in items:
                if item.get("type") != "text" or not item.get("text"):
                    continue
                probe = re.sub(r"\s+", "", str(item["text"]))[:24]
                if len(probe) < 6:
                    continue
                at = compact.find(probe, cursor)
                if at < 0:
                    continue
                cursor = at
                idx["anchors"].append((pos[at], int(item.get("page_idx", 0)) + 1))
        doc_cache[key] = idx
        return idx

    def locate(idx, raw):
        # Chunk boundaries can cut through a tag, leaving "sup>" at the start or "<su" at the end
        t = re.sub(r"^\s*/?[A-Za-z]{1,10}>", "", str(raw or ""))
        t = re.sub(r"<[^>]*$", "", tag_re.sub("", t))
        compact_raw = re.sub(r"\s+", "", t)
        compact = idx["compact"]
        if not compact or len(compact_raw) < 10:
            return None, None
        at = -1
        for shift in (0, 40, 80, 160):
            probe = compact_raw[shift:shift + 30]
            if len(probe) < 10:
                break
            at = compact.find(probe)
            if at >= 0:
                at = max(0, at - shift)
                break
        if at < 0:
            return None, None
        end_at = -1
        for shift in (0, 40, 80, 160):
            probe = compact_raw[max(0, len(compact_raw) - 30 - shift):len(compact_raw) - shift]
            if len(probe) < 10:
                break
            end_at = compact.find(probe, at)
            if end_at >= 0:
                break
        start = idx["pos"][at]
        end = idx["pos"][end_at] if end_at >= 0 else start
        return start, end

    def section_path(idx, offset):
        stack = []
        for h_off, level, title in idx["headings"]:
            if h_off > offset:
                break
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
        return " › ".join(t for _, t in stack)

    def page_at(idx, offset):
        anchors = idx["anchors"]
        if not anchors or offset is None:
            return None
        i = bisect.bisect_right([a[0] for a in anchors], offset) - 1
        return anchors[max(i, 0)][1]

    def meta(source, kind):
        path = str(source or "")
        name = Path(path).stem
        low = path.lower()
        kind_l = str(kind or "").lower().strip()
        if ("官微" in path) or ("官网" in path) or ("wechat" in low):
            doc_type = "wechat"
        elif "cnki" in low or kind_l == "cnki":
            doc_type = "cnki"
        elif kind_l in ("pdf", "markdown", "md", "html", "docx", "txt"):
            doc_type = kind_l if kind_l != "md" else "markdown"
        elif kind_l:
            doc_type = kind_l
        else:
            doc_type = "unknown"
        date_m = date_in_name_re.search(name)
        date = date_m.group(0) if date_m else ""
        if date:
            year = date[:4]
        else:
            year_m = year_in_name_re.search(name)
            year = year_m.group(1) if year_m else ""
        title = name.split(date, 1)[-1].lstrip("_- ") if date else name
        title = re.sub(r"^(?:19|20)\d{2}[_:\-\s]+", "", title).strip() or name
        author_guess = ""
        am = re.match(r"^([\u4e00-\u9fff]{2,4})[_-]", title)
        if am and len(title) > len(am.group(0)) + 4:
            author_guess = am.group(1).strip()
            title = title[len(am.group(0)):].strip() or title
        return doc_type, year, date, title, author_guess

    # ---------- per-chunk pass ----------
    def col(name):
        return out[name] if name in out.columns else [""] * len(out)

    rows = []
    fig_ref_re = re.compile(r"(图|表)\s*([0-9]+)")
    for cleaned, raw, source, kind, text_path in zip(
        col("cleaned_chunk"), col("raw_chunk"), col("source"), col("kind"), col("text_path")
    ):
        doc_type, year, date, title, author_guess = meta(source, kind)
        idx = doc_index(text_path)
        front = idx["front"] or extract_front(raw)

        text = html_tables_to_md(cleaned)
        text = fix_encoding(text)
        text = strip_headers_footers(text, doc_type == "wechat")
        text = re.sub(r"\n{3,}", "\n\n", img_link_re.sub("", text)).strip()
        text, pii_n = mask_pii(text)

        new_nums = sorted(number_set(text) - number_set(fix_encoding(raw)))
        severe = len(new_nums) > 3

        weak_title = (
            not title
            or title.lower() in ("full", "index", "document")
            or re.fullmatch(r"[\w\-]{16,}", title)
            or (re.fullmatch(r"[A-Za-z0-9_\-\s]+", title) and re.search(r"[\u4e00-\u9fff]", idx["front"].get("h1", "")))
        )
        if weak_title and idx["front"].get("h1"):
            title = idx["front"]["h1"]
        start, end = locate(idx, raw)
        p_start, p_end = page_at(idx, start), page_at(idx, end)

        refs = []
        for m in fig_ref_re.finditer(text):
            label = m.group(1) + m.group(2)
            if label not in refs:
                refs.append(label)

        rows.append({
            "kb_text": text,
            "fidelity_ok": not severe,
            "fidelity_severe": severe,
            "invented_numbers": ",".join(new_nums),
            "invented_number_count": len(new_nums),
            "pii_masked": pii_n,
            "classified_marker": bool(classified_re.search(text)),
            "doc_type": doc_type,
            "year": year or front.get("year", ""),
            "doc_date": date,
            "title": title,
            "author": front.get("author") or author_guess,
            "journal": front.get("journal", ""),
            "volume": front.get("volume", ""),
            "issue": front.get("issue", ""),
            "doi": front.get("doi", ""),
            "abstract": front.get("abstract", ""),
            "keywords": front.get("keywords", ""),
            "section_path": section_path(idx, start) if start is not None else "",
            "page_start": p_start,
            "page_end": p_end if p_end is not None else p_start,
            "figure_refs": ",".join(refs),
            "glossary_terms": "",
            "source_key": str(source or ""),
        })

    # ---------- tables split across chunks: carry header and 表N caption ----------
    sep_re = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
    caption_re = re.compile(r"^\s*表\s*[0-9]+")
    last_header, pending_caption = {}, {}
    for rec in rows:
        src = rec["source_key"]
        lines = rec["kb_text"].split("\n")
        first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
        if first is not None and lines[first].lstrip().startswith("|"):
            has_sep = first + 1 < len(lines) and sep_re.match(lines[first + 1].strip())
            hdr = last_header.get(src)
            if not has_sep and hdr and hdr[0].count("|") == lines[first].count("|"):
                lines[first:first] = list(hdr)
            cap = pending_caption.get(src)
            if cap and cap not in "\n".join(lines[:4]):
                lines[first:first] = [cap, ""]
        for i in range(len(lines) - 1):
            if lines[i].lstrip().startswith("|") and sep_re.match(lines[i + 1].strip()):
                last_header[src] = (lines[i], lines[i + 1])
        tail = next((ln for ln in reversed(lines) if ln.strip()), "")
        pending_caption[src] = tail.strip() if caption_re.match(tail) else None
        rec["kb_text"] = "\n".join(lines)

    for rec in rows:
        text = rec["kb_text"]
        rec["glossary_terms"] = glossary_terms(text)
        header = "《%s》" % rec["title"] if rec["title"] else ""
        if rec["section_path"]:
            header = (header + " › " if header else "") + rec["section_path"]
        rec["context_header"] = header
        rec["embed_text"] = (header + "\n" + text) if header else text
        rec["kb_id"] = hashlib.sha1((rec["source_key"] + "\n" + text).encode("utf-8", "ignore")).hexdigest()[:16]
        rec["block_type"] = "text"
        rec["pipeline_version"] = PIPELINE_VERSION
        rec["parser"] = PARSER_ID

    built = pd.DataFrame(rows, index=out.index).drop(columns=["source_key"])
    for c in ("page_start", "page_end"):
        built[c] = pd.array([None if v is None or v != v else int(v) for v in built[c]], dtype="Int64")
    for c in built.columns:
        out[c] = built[c]
    out["cleaned_chunk"] = out["kb_text"]

    if has_export:
        run_id = str(out["run_id"].iloc[0]) if "run_id" in out.columns else ""
        with Path(EXPORT_PATH + ".runlog.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "run_id": run_id,
                "step": "prepare_kb_chunks",
                "chunks": int(len(out)),
                "from_cache": int(out["clean_cached"].fillna(False).astype(bool).sum()),
                "clean_status": {k: int(v) for k, v in out["clean_status"].value_counts().items()},
                "raw_fallback": int(out["clean_fallback"].sum()),
                "fidelity_severe": int(out["fidelity_severe"].sum()),
                "pii_masked": int(out["pii_masked"].sum()),
                "classified_marker_chunks": int(out["classified_marker"].sum()),
                "located_in_document": int(out["page_start"].notna().sum()),
                "with_section_path": int((out["section_path"] != "").sum()),
            }, ensure_ascii=False) + "\n")
    return out
