def extract_figure_jobs(df):
    """One row per usable figure: caption, legend, body mentions, metadata, VQA input."""
    import base64
    import hashlib
    import io
    import json
    import re
    from pathlib import Path
    import pandas as pd

    EXPORT_PATH = r"{{FIGURE_EXPORT_PATH}}"
    SKIP_DONE = True
    MAX_EDGE = 1024
    MIN_EDGE = 80
    MIN_AREA = 120 * 120
    MAX_ASPECT = 8.0
    REPEAT_DOCS_AS_LOGO = 3

    cols = [
        "figure_id", "source", "kind", "text_path", "image_path", "image_sha1",
        "figure_label", "figure_kind", "caption", "caption_en", "legend",
        "body_mentions", "doc_type", "year", "title", "vqa_input",
    ]
    if df is None or getattr(df, "empty", True) or "text_path" not in df.columns:
        return pd.DataFrame(columns=cols)

    img_re = re.compile(r"!\[[^\]]*\]\(([^)\s]+\.(?:jpe?g|png|webp|gif|bmp))\)", re.I)
    tag_re = re.compile(r"</?(?:sub|sup|span|b|i|em|strong)[^>]*>", re.I)
    cap_re = re.compile(
        r"^\s*(图|圖|表)\s*([0-9０-９]+(?:[\-－—.．][0-9０-９]+)?|[一二三四五六七八九十]+)\s*[\u3000 ：:.．]?\s*(.*)$"
    )
    cap_en_re = re.compile(r"^\s*(Fig(?:ure)?|Table|Fi)\s*[.．]?\s*\d+", re.I)
    legend_re = re.compile(r"[—–\-]{2,}|^\s*[（(]?[a-zA-Z0-9][)）]\s*\S|^\s*注[:：]")

    def clean_line(s):
        s = tag_re.sub("", str(s or ""))
        s = s.replace("\u3000", " ")
        return re.sub(r"[ \t]+", " ", s).strip()

    def find_caption(lines, idx):
        """Look after the image first (CNKI layout), then before it."""
        legend, caption, caption_en, label, fkind = [], "", "", "", ""
        seen = 0
        for line in lines[idx + 1:]:
            s = clean_line(line)
            if not s:
                continue
            if img_re.search(line) or s.startswith("#"):
                break
            seen += 1
            m = cap_re.match(s)
            if m and not caption:
                caption = s
                label = "%s%s" % (m.group(1), m.group(2))
                fkind = "table_image" if m.group(1) == "表" else "figure"
                continue
            if caption and cap_en_re.match(s) and not caption_en:
                caption_en = s
                break
            if caption:
                break
            if legend_re.search(s) and len(s) < 300:
                legend.append(s)
            if seen >= 4:
                break
        if not caption:
            back = 0
            for line in reversed(lines[max(0, idx - 4):idx]):
                s = clean_line(line)
                if not s:
                    continue
                back += 1
                m = cap_re.match(s)
                if m:
                    caption = s
                    label = "%s%s" % (m.group(1), m.group(2))
                    fkind = "table_image" if m.group(1) == "表" else "figure"
                    break
                if back >= 2:
                    break
        return caption, caption_en, "\n".join(legend), label, fkind or "figure"

    def body_mentions(text, label, caption):
        if not label:
            return ""
        num = re.escape(label[1:])
        kind = re.escape(label[0])
        pat = re.compile(r"[^。！？\n]*%s\s*%s(?![0-9])[^。！？\n]*[。！？]?" % (kind, num))
        out = []
        for m in pat.finditer(text):
            s = clean_line(m.group(0))
            if not s or s == caption or cap_re.match(s):
                continue
            if s not in out:
                out.append(s[:200])
            if len(out) >= 2:
                break
        return "\n".join(out)

    def meta(source, kind):
        path = str(source or "")
        name = Path(path).stem
        low = path.lower()
        kind_l = str(kind or "").lower().strip()
        if ("官微" in path) or ("官网" in path) or ("wechat" in low):
            doc_type = "wechat"
        elif "cnki" in low or kind_l == "cnki":
            doc_type = "cnki"
        else:
            doc_type = kind_l or "unknown"
        date_m = re.search(r"(19|20)\d{2}-\d{2}-\d{2}", name)
        year_m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", name)
        year = date_m.group(0)[:4] if date_m else (year_m.group(1) if year_m else "")
        title = name.split(date_m.group(0), 1)[-1].lstrip("_- ") if date_m else name
        title = re.sub(r"^(?:19|20)\d{2}[_:\-\s]+", "", title).strip() or name
        return doc_type, year, title

    def load_image(path):
        raw = Path(path).read_bytes()
        sha = hashlib.sha1(raw).hexdigest()
        size = None
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(raw))
            size = im.size
        except Exception:
            im = None
        return raw, sha, size, im

    def data_url(raw, im, path):
        mime = "image/jpeg"
        if im is not None:
            try:
                im = im.convert("RGB")
                w, h = im.size
                scale = min(1.0, float(MAX_EDGE) / float(max(w, h, 1)))
                if scale < 1.0:
                    im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=70)
                raw = buf.getvalue()
            except Exception:
                im = None
        if im is None:
            mime = {
                ".png": "image/png",
                ".webp": "image/webp",
                ".gif": "image/gif",
            }.get(Path(path).suffix.lower(), "image/jpeg")
        return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))

    done = set()
    if SKIP_DONE and "{{" not in EXPORT_PATH:
        p = Path(EXPORT_PATH)
        if p.is_file():
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("desc_ok") and rec.get("figure_id"):
                    done.add(rec["figure_id"])

    # Pass 1: collect candidates and per-image doc counts (logos repeat across papers)
    cands = []
    sha_docs = {}
    for rec in df.to_dict(orient="records"):
        md_path = Path(str(rec.get("text_path") or ""))
        if not md_path.is_file():
            continue
        text = md_path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        seen_in_doc = set()
        for idx, line in enumerate(lines):
            m = img_re.search(line)
            if not m:
                continue
            image_path = (md_path.parent / m.group(1)).resolve()
            if not image_path.is_file():
                continue
            _, sha, size, _ = load_image(image_path)
            if sha in seen_in_doc:
                continue
            seen_in_doc.add(sha)
            sha_docs.setdefault(sha, set()).add(str(md_path))
            cands.append((rec, md_path, text, lines, idx, image_path, sha, size))

    stats = {
        "documents": int(len(df)),
        "images_found": len(cands),
        "skipped_logo_repeated": 0,
        "skipped_too_small": 0,
        "skipped_extreme_aspect": 0,
        "skipped_already_described": 0,
        "no_caption": 0,
        "sent_to_vision": 0,
    }
    rows = []
    for rec, md_path, text, lines, idx, image_path, sha, size in cands:
        if len(sha_docs.get(sha, ())) >= REPEAT_DOCS_AS_LOGO:
            stats["skipped_logo_repeated"] += 1
            continue
        if size:
            w, h = size
            if min(w, h) < MIN_EDGE or w * h < MIN_AREA:
                stats["skipped_too_small"] += 1
                continue
            if max(w, h) / float(max(1, min(w, h))) > MAX_ASPECT:
                stats["skipped_extreme_aspect"] += 1
                continue
        source = rec.get("source") or ""
        figure_id = hashlib.sha1((str(source) + "\n" + sha).encode("utf-8")).hexdigest()[:16]
        if figure_id in done:
            stats["skipped_already_described"] += 1
            continue
        caption, caption_en, legend, label, fkind = find_caption(lines, idx)
        if not caption:
            stats["no_caption"] += 1
        mentions = body_mentions(text, label, caption)
        doc_type, year, title = meta(source, rec.get("kind"))
        label = label or "未编号插图"
        raw, _, _, im = load_image(image_path)
        parts = [
            "这是一篇期刊论文中的%s。" % ("表格截图" if fkind == "table_image" else "插图"),
            "请用简体中文写 2 到 5 句说明，供知识库检索使用：",
            "1. 先说明图的类型（装置示意图、流程图、曲线图、柱状图、照片、表格等）；",
            "2. 再描述图中看得见的内容：组成部件、坐标轴含义、曲线或数据趋势、标注文字；",
            "3. 只写图中能看清或图注已给出的数字，看不清就写「图中数值不可辨」，不要推测；",
            "4. 不要输出标题、列表符号或 Markdown。",
            "论文题目：%s" % (title or "（未知）"),
            "图注：%s" % (caption or "（原文没有图注）"),
        ]
        if caption_en:
            parts.append("英文图注：%s" % caption_en)
        if legend:
            parts.append("图例：%s" % legend)
        if mentions:
            parts.append("正文提及：%s" % mentions)
        rows.append({
            "figure_id": figure_id,
            "source": source,
            "kind": rec.get("kind") or "",
            "text_path": str(md_path),
            "image_path": str(image_path),
            "image_sha1": sha,
            "figure_label": label,
            "figure_kind": fkind,
            "caption": caption,
            "caption_en": caption_en,
            "legend": legend,
            "body_mentions": mentions,
            "doc_type": doc_type,
            "year": year,
            "title": title,
            "vqa_input": [
                {"type": "image_url", "image_url": {"url": data_url(raw, im, image_path)}},
                {"type": "text", "text": "\n".join(parts)},
            ],
        })
    stats["sent_to_vision"] = len(rows)
    if "{{" not in EXPORT_PATH:
        stats_path = Path(EXPORT_PATH + ".extract_stats.json")
        stats_path.parent.mkdir(parents=True, exist_ok=True)
        stats_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    if not rows:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(rows, columns=cols)
