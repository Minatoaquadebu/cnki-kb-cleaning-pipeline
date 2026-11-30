# KB Text Cleaning Pipeline（可移植包）

把 PDF / Markdown 论文清洗成可检索的知识库 JSONL，可在 DataFlow-WebUI 中直接导入使用。

本包从院发 CNKI 清洗实践中抽离，**不含 API Key、不含本机绝对路径、不含真实论文原文**。样例文本为虚构演示数据。

**版本 2.2.1（kb-clean-2.2）**：文档级准入、敏感信息脱敏与密级拦截、章节路径与页码溯源、语义漂移/否定词/术语保真、跨批次近重、术语表标注、离线评测；`process_fns/` 为唯一源码真相，改完后必须 `python scripts/sync_process_fns.py`。

## 管线做什么

默认使用 `pipeline/cleaning_only.json`（10 步）：

1. **FileOrURLToMarkdownConverterAPI** — PDF 经 MinerU 转 Markdown（已有 md 可跳过解析逻辑，直接给 `text_path`）
2. **KBCChunkGenerator** — `bert-base-chinese`，`chunk_size`/`chunk_overlap` 为 **token** 预算（默认 1600/240），recursive
3. **stitch_broken_tables** — 先做**文档级准入**（整篇丢弃：解析为空 `empty_parse`、乱码 `garbled_parse`、碎片化 `fragmented_parse`、带密级标记 `classified_marker`、非论文条目如目录/征稿/启事/简讯/更正 `non_article`），再合并被切断的 HTML 表和过短的块（去掉标签后不足 120 字的块并入相邻块，合并后不超过 2000 字，并去掉相邻块的重叠部分）；原文已在清洗缓存里的块不再送 LLM
4. **KBCTextCleaner** — LLM 清洗（中文 `KnowledgeCleanerPrompt`）
5. **prepare_kb_chunks** — 保真判定、回退原文、表转 MD、元数据、页眉页脚与官微模板句（关注我们/扫码/阅读原文/编辑：…）清理、个人信息脱敏、章节路径与页码、跨块表头/表题补齐、术语标注
6. **NgramSampleEvaluator** — 重复度评分
7. 质量指标列 — `LineDupRatio` / `NgramRepeatRatio` / `kb_ok`
8. **quality_gate**（替代原 GeneralFilter）— 丢掉带密级标记、过短、破表、高重复、严重数字编造的块，每条记原因
9. **keep_body_chunks** — 丢掉参考文献（中/英）与作者上标列表等公式噪声；含 `=`、`\frac` 等真实公式的块保留
10. **export_kb_corpus** — 精确 + SimHash 近重（**同时比对已有导出**），按 `kb_id` 增量合并；准入被拒的文献从导出中删除

### 清洗保真（prepare_kb_chunks）

清洗结果出现下列情况时，该块回退为原文并标 `clean_fallback=true`，`clean_status` 记原因：

| `clean_status` | 判定 |
|---|---|
| `failed` | LLM 请求失败或返回空 |
| `prompt_leak` | 输出里混入了清洗提示词本身（`Processing Steps:` / `[Tag Analysis]` 等）；若只是追加在末尾，会直接切掉，不回退 |
| `truncated` | 清洗后不到原文 35% |
| `drifted` | 清洗结果的字二元组只有不到 60% 能在原文找到（改写过度/串文） |
| `negation_loss` | 原文否定词（不/未/无/非/禁止…）≥3 个，清洗后少了 40% 以上而篇幅基本没减 |
| `term_loss` | 原文英文术语/缩写/单位 ≥5 个，清洗后丢了 40% 以上 |

数字编造（清洗后出现原文没有的数字）仍由 `invented_numbers` / `fidelity_severe` 记录，严重时在 quality_gate 丢弃。

术语比对会忽略空格、连字符、上下标写法（`m<sup>3</sup>` 与 `m^3`）、LaTeX 命令和图片链接，因为 LLM 常把 MinerU 粘连的英文（`Thethree`）重新分词，这不算丢失。清洗器在块被切断处加的 `/*...*/` 会被删掉，不再导致整块丢弃。

阈值在 12 篇真实论文（700 块，DeepSeek 清洗）上校准过：99.5% 的块字二元组包含率在 0.87 以上，0.6 的漂移阈值只命中提示词泄漏；有否定词的块清洗后否定词全部保留，没有误报；校准后回退原文的块只剩原文本身就是 `<sub>` 乱码的 2 块。

### 敏感信息

- 邮箱、身份证号、手机/座机号替换为 `[邮箱]`、`[证件号]`、`[电话]`，替换次数记在 `pii_masked`。
- 「密级：秘密」「机密★」「内部资料 注意保密」等标记：出现在文献前 3000 字时整篇拒收，出现在单块里时该块丢弃（`classified_marker`）。这是兜底拦截，不能替代入库前的人工定密审查。

### 检索用字段

| 字段 | 内容 |
|---|---|
| `section_path` | 块所在章节，如 `2 实验方法 › 2.1 样品制备`（按编号深度推断层级） |
| `page_start` / `page_end` | PDF 页码（1 起），来自 MinerU 的 `*_content_list.json`；没有该文件时为空 |
| `context_header` | `《标题》 › 章节` |
| `embed_text` | `context_header` + 正文，建议用它做向量化，`kb_text` 用于展示 |
| `glossary_terms` | 命中术语表的规范名（只标注，不改写正文） |
| `figure_refs` | 块中提到的「图N/表N」 |

术语表在 `pipeline/glossary.tsv`（每行：规范名 Tab 变体1\|变体2），改完运行 `python scripts/sync_process_fns.py` 写入管线。

可选：`pipeline/cleaning_plus_qa.json` 在导出后再做 Text2QA + 过滤（多消耗 LLM 调用）。

## 运行产物

导出文件 `X.jsonl` 旁边会生成：

| 文件 | 内容 |
|------|------|
| `X.jsonl.report.json` | 本次运行各步计数：文档准入拒收、缓存命中、清洗状态分布、各原因丢弃数、去重数（批内 / 与已有导出 / 替换已有）、导出数 |
| `X.jsonl.doc_rejects.jsonl` | 本次整篇拒收的文献及原因 |
| `X.jsonl.rejects.jsonl` | 本次被丢弃的块及 `drop_reason`（classified_marker / too_short / table_fragment / repetitive_ngrams / duplicate_lines / invented_numbers / bibliography / formula_noise …） |
| `X.jsonl.clean_cache.jsonl` | 原文哈希 → 清洗结果；原文未变的块重跑时不再调用 LLM |
| `X.jsonl.runlog.jsonl` | 历次运行的分步日志 |

- 回退原文的块不进缓存，下次运行会重试清洗。
- 导出记录带 `text_hash` 和 `simhash`，下一次运行据此与已有内容查重；CNKI 来源的块可以替换已有的官微近重块，反之不行。
- 换了清洗提示词或模型时，把 `03_stitch_broken_tables.py` 里的 `CLEAN_CACHE_VERSION` 改掉，旧缓存即失效。
- 文本块里的图片链接会被去掉，块中提到的「图N/表N」记在 `figure_refs`，合并时用来关联插图块。

## 插图管线（kb-figure-2.0）

`pipeline/figure_blocks.json`（3 步），输入是**已经由 MinerU 解析好的** `full.md`（同目录有 `images/`），不会重新解析 PDF：

1. **extract_figure_jobs** — 每张图一行：识别「图N / 表N」图注（图后优先、再看图前）、英文图注、图例行，以及正文里「如图N所示」的句子；丢掉过小、过细长的图和在 ≥3 篇文献里重复出现的图（期刊 logo 等）；已有合格说明的图直接跳过，重跑不重复付费
2. **PromptedVQAGenerator** — 视觉模型根据原图 + 上述上下文写中文说明
3. **assemble_figure_blocks** — 检查说明（空、拒答、过短、出现上下文里没有的数字），拼成「图注 + 图例 + 图像说明 + 原图」块，按 `figure_id` 合并写入导出文件；失败的重试不会覆盖已有的合格说明

```bash
python scripts/materialize_pipeline.py \
  --template pipeline/figure_blocks.json \
  --vision-serving-id YOUR_VISION_SERVING_ID \
  --figure-export-path "$DATAFLOW_WEBUI/backend/data/kb_corpus/figure_blocks.jsonl" \
  --out pipeline/materialized_figures.json
```

视觉 Serving 必须是支持图像输入的 OpenAI 兼容模型。

## 合并文本库与插图库

```bash
python scripts/merge_kb_corpus.py \
  --text   kb_corpus/cleaned_corpus.jsonl \
  --figures kb_corpus/figure_blocks.jsonl \
  --out    kb_corpus/merged_corpus.jsonl
```

输出是新文件，两个输入不变；每行带 `block_type`（`text` / `figure`）。默认跳过 `desc_ok=false` 的插图。提到某张图的文本块会带 `related_figures`（同一文献、同一图号的插图块 id）。

插图导出旁另有 `.report.json`（跳过原因计数、说明合格/失败数）和 `.extract_stats.json`。

## 离线评测

改规则前后用同一批人工标注衡量，不调用 LLM：

```bash
# 1. 从一次运行里按层抽样（保留/回退/各丢弃原因各 20 条），追加到标注集
python scripts/build_eval_set.py --export kb_corpus/cleaned_corpus.jsonl --out eval/gold.jsonl
# 2. 人工在 eval/gold.jsonl 里把 "label" 填成 "keep" 或 "drop"
# 3. 改规则、重跑后打分：准确率、丢弃精确率/召回率、误删按原因分布
python scripts/eval_offline.py score --gold eval/gold.jsonl --export kb_corpus/cleaned_corpus.jsonl
# 4. 对比两份导出：增删改行数、各文献块数变化、clean_status 分布、字段覆盖率
python scripts/eval_offline.py compare --old old.jsonl --new kb_corpus/cleaned_corpus.jsonl
```

标注项用 `eval_id`（来源 + 归一化文本的哈希）匹配，找不到时退回按 `source` + `chunk_idx` 匹配；重复运行 `build_eval_set.py` 只追加新条目，不会覆盖已填的标签。

## 你需要准备

1. 已安装并可打开的 **DataFlow-WebUI**（本机 `http://127.0.0.1:8000`）
2. 在 **Serving Manager** 配好一条 `APILLMServing_request`（DeepSeek / 其他 OpenAI 兼容 / 局域网模型均可）
3. 记下该 Serving 的 **id**
4. MinerU 可用（若输入是 PDF）；若只有 Markdown，见下文「只用 Markdown」
5. 切块用的 `bert-base-chinese` tokenizer 已在本地缓存。管线运行在 Ray worker 里，联网下载失败时会直接报 `Failed to initialize Operator: KBCChunkGenerator`，建议先在同一个 Python 环境里执行一次：

   ```bash
   python -c "from transformers import AutoTokenizer; AutoTokenizer.from_pretrained('bert-base-chinese')"
   ```

   若设置了 `HF_ENDPOINT` 镜像但下载报 `Distant resource does not seem to be on huggingface.co`，可临时改用官方地址再执行。

**不要**把 API Key 写进本仓库或 issue。

## 快速开始（推荐）

假设：

- WebUI 仓库根目录为 `DATAFLOW_WEBUI`
- 本包目录为 `PACK`（即本 README 所在目录）
- Serving id 为 `YOUR_SERVING_ID`

### 1. 生成样例数据集（可先跑通）

```bash
cd PACK
python scripts/prepare_sample_dataset.py
```

会得到 `samples/input.ready.jsonl`，指向虚构样例 `samples/markdown/sample_paper.md`。

在 WebUI → **Data Preparation** 注册该 JSONL，记下 **dataset id**。

### 2. 填入路径与 Serving，生成可导入配置

在 Windows PowerShell 示例（请改成你的真实路径）：

```powershell
cd PACK
python scripts/materialize_pipeline.py `
  --template pipeline/cleaning_only.json `
  --serving-id YOUR_SERVING_ID `
  --intermediate-dir "$env:DATAFLOW_WEBUI\backend\data\kbc_user_papers" `
  --export-path "$env:DATAFLOW_WEBUI\backend\data\kb_corpus\cleaned_corpus.jsonl" `
  --out pipeline/materialized.json
```

Linux / macOS：

```bash
cd PACK
python scripts/materialize_pipeline.py \
  --template pipeline/cleaning_only.json \
  --serving-id YOUR_SERVING_ID \
  --intermediate-dir "$DATAFLOW_WEBUI/backend/data/kbc_user_papers" \
  --export-path "$DATAFLOW_WEBUI/backend/data/kb_corpus/cleaned_corpus.jsonl" \
  --out pipeline/materialized.json
```

### 3. 导入 WebUI

WebUI 已启动时：

```bash
python scripts/import_into_webui.py \
  --pipeline pipeline/materialized.json \
  --dataset-id YOUR_DATASET_ID \
  --base-url http://127.0.0.1:8000
```

然后在画布打开新管线并执行。跑完后查看 `--export-path` 指向的 JSONL。

若自动导入失败，也可在 WebUI 里新建管线，对照 `pipeline/materialized.json` 里的算子与参数手工配置；`pipeline/process_fns/` 下有各 `PandasOperator` 源码便于复制。

## 换成自己的 PDF / Markdown

输入 JSONL 每行至少：

```json
{"source": "C:/path/to/paper.pdf", "kind": "pdf"}
```

或已有 Markdown：

```json
{"source": "C:/path/to/paper.md", "kind": "markdown", "text_path": "C:/path/to/paper.md"}
```

- `kind=pdf`：走 MinerU，结果写到 `INTERMEDIATE_DIR`
- `kind=markdown`：请同时提供可读的 `text_path`（可与 `source` 相同）

一次可多行。先用 1～2 篇试跑，再上全量。

## Serving 怎么填

WebUI → **Serving Manager** → 新建 `APILLMServing_request`：

| 字段 | 示例 |
|------|------|
| `api_url` | `https://api.deepseek.com/v1/chat/completions` 或 `http://192.168.x.x:8000/v1/chat/completions` |
| `model_name` | 与服务端一致 |
| API Key | 只保存在本机 Serving，勿提交 Git |

把生成的 Serving **id** 传给 `materialize_pipeline.py --serving-id`。

## 目录说明

```
cnki-kb-cleaning-pipeline/
  README.md
  LICENSE
  requirements.txt           # 仅单测依赖（pandas/pytest）
  pipeline/
    cleaning_only.json       # 由 sync 从 process_fns 生成内联代码
    cleaning_plus_qa.json
    figure_blocks.json       # 插图说明管线
    glossary.tsv             # 术语表（sync 时写入 prepare_kb_chunks）
    process_fns/             # ★ 文本管线源码（改这里）
    figure_fns/              # ★ 插图管线源码（改这里）
  tests/
    test_process_fns.py
  samples/
    markdown/sample_paper.md
    input.jsonl
  scripts/
    sync_process_fns.py      # process_fns / figure_fns → JSON
    merge_kb_corpus.py       # 文本库 + 插图库 → 合并库
    build_eval_set.py        # 抽样生成人工标注集
    eval_offline.py          # 按标注打分 / 对比两份导出
    materialize_pipeline.py
    import_into_webui.py
    prepare_sample_dataset.py
    patch_local_webui_pipelines.py  # 可选：同步到本机 WebUI registry
```

## 修改 process_fn 后

```bash
python scripts/sync_process_fns.py
python -m pytest tests/ -q
```

再 `materialize` / 导入。不要只改 JSON 里转义字符串。

## 单测

```bash
pip install -r requirements.txt
python -m pytest tests/ -q
```

## 注意

- 导出为增量合并：本批出现的文献会整篇替换旧块，其他文献保留；若要全新文件请换 `--export-path` 或先删旧 JSONL。
- 元数据来自文件名 + 文档前 5000 字（`text_path`）的作者/摘要/关键词/卷期/DOI/一级标题，同一文献所有块共享；未做 Crossref 级抽取。CNKI 文件名不含年份，`year` 依次取自文件名、「文章编号 …(2020)」、DOI 中的年份段、「2019年第3期」、收稿日期和会议编号；在 199 篇院发论文上覆盖约 71%，其余首页本身没有年份。
- 章节与页码靠把块文本回贴到 `full.md` 定位；LLM 清洗前的原文用于定位，所以清洗改写不影响，但 MinerU 输出缺失时这些字段为空。
- 文档准入的「非论文」判定只对 CNKI 来源生效，且篇幅 ≥8000 字或出现「摘要/关键词/引言」的文献不会被判为非论文。
- LLM 步骤仍受 Serving/Ray 调度约束；后处理已去掉脆弱硬删，但不是多进程并行重写。
- 历史任务的 DeepSeek 缓存命中率不会出现在本包里；那是 WebUI Serving 运行时统计。
- 请勿上传他人版权论文或密钥到公开仓库。

## 许可证

MIT（见 `LICENSE`）。DataFlow / DataFlow-WebUI 本身遵循其上游许可证。
