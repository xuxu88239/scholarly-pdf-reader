---
name: scholarly-pdf-reader
description: 科研 PDF 的版式感知解析与证据化阅读。用于一键解读文献：逐字提取正文/图注/脚注/参考文献、还原双栏多栏阅读顺序、重建表格行列结构、识别章节层级、保真公式与特殊字符、处理扫描件 OCR，并让每段文字和每张表格可回指原文页码与区块，再完成题目要求的翻译、问答、提取或核验。不用于脱离原文的写作、一般审稿或不需要读取文档的问答。
---

# Scholarly PDF Reader：提得全、排得对、拆得清、核得回

## 0. 目标与硬边界

先解析真实 PDF，再按 `task.md` 作答。解析底座逐字保留行文本与坐标；章节、段落、表格、公式与图形关联是**显式标注的候选结构**，不冒充人工确认真值。读不出的内容如实标注，绝不靠猜补齐。

禁止：按文件名或领域标签猜内容；用模型记忆或联网结果补原文；把未报告、无法判断与材料冲突混为一谈；生成预制案例答案；伪造预览、日志或运行状态。图表与公式只做结构识别，不解释科学含义。

## 1. 确定性入口：先留下可用部分结果

平台把本 Skill 安装到 `/skills/weekly-skill`。以 `SKILL.md` 的真实父目录为 `SKILL_DIR`，脚本一律用绝对路径调用：

```bash
SKILL_DIR=/skills/weekly-skill
mkdir -p /app/work /app/output
python "$SKILL_DIR/scripts/sk_entry.py" \
  --skill-dir "$SKILL_DIR" --input /input \
  --work /app/work --output /app/output
```

入口先按 `/input/case.json` 的 `case_id` 与 `output_contract` 写出诚实 `partial` 骨架，再解析 PDF。解析子进程上限 180 秒、OCR 总上限 120 秒，为 Agent 作答保留预算。

**解析后端按可用性自动选择，任何一层缺失都不会崩溃**：PyMuPDF（字体、上下标、图形边界、裁图）→ poppler `pdftotext -bbox-layout`（词级坐标、几何上下标、`pdftoppm` 预览）→ pypdf（页级精度文本）→ 全部失败则写 `failure` 报告。实际后端、尝试记录与能力差异写入 `parse_report.json` 的 `backend` 与 `uncertainty`（`backend_fallback`）。

若输入缺失或解析失败，保留 `/app/output/result.json`，读 `status_reason` 与 `uncertainty`，不要猜内容。加密、无文字层、版式歧义、损坏字体分别记录。

## 2. 读取解析产物，而非凭印象作答

`/app/work`（同份复制到 `/app/output/parsed/`）：

| 文件 | 用途与权威级别 |
|---|---|
| `task.md` | 实际任务边界 |
| `blocks.jsonl` | **逐字行/区域权威记录**：`evidence_id`、页码、bbox、角色、栏号、阅读序号 |
| `evidence-index.jsonl` | 行、表格、公式、图注的统一检索与引文校验索引 |
| `document.md` | 带行证据锚点的原版式阅读顺序文本 |
| `structured.md` | 段落阅读视图；仅展示，逐字依据仍是行记录 |
| `paragraphs.json` | 段落候选：组成行 ID、页码与 bbox；跨行拼接不是逐字原文 |
| `sections.json` | 标题层级、章节行范围、作者/单位候选；启发式未确认 |
| `tables.json`、`tables.md` | 行列与逐格文本/bbox；几何结果标 `candidate_unverified` |
| `equations.json` | 字符级公式候选、上下标标记与编号来源行；不做 LaTeX 结构还原 |
| `paper-figures.json` | 全部图表题注起始行，不受裁图成功与否影响 |
| `figures.json` | 图形边界支持的裁图或 caption-only 记录、哈希与失败原因 |
| `previews/page-*.png` | 页面渲染，供版式与异常核查 |
| `parse_report.json` | 后端、页数、栏数、质量信号、OCR、交叉校验、不确定性与变更记录 |

先读任务与报告，再按章节和关键词检索，避免反复读入全文：

```bash
# 无查询词：返回记录数与章节清单
python "$SKILL_DIR/scripts/search_evidence.py" --work /app/work
# 多个 --query 为 AND；可用 --regex、--page、--kind、--context、--limit
python "$SKILL_DIR/scripts/search_evidence.py" --work /app/work \
  --query "关键词" --query "另一关键词" --context 2 --limit 12
```

## 3. 版式与结构纪律（对应题目五个方向）

1. **多栏阅读顺序**：栏缝由文本占用区间与低占用间隙推断，支持有充分证据的 1–3 栏，不使用固定页面中线；全宽块切分阅读带，带内先栏后 `(y, x)`；竞争性栏界回退单栏并标 `layout_ambiguous`。页眉页脚保留在索引中，但以 `role=running` 排除正文流；边注、脚注按位置与字号标 `footnote` 候选；跨页段落只在同栏且几何连续时由 `paragraphs.json` 标候选，不擅自拼接语义。
2. **复杂表格**：优先 pdfplumber 单元格；几何回退限同栏且多行 x 对齐，输出 Markdown/JSON 与逐格 bbox。合并单元格、跨页续表保持 `not_evaluated`，不得擅自拼接。
3. **章节与版式结构**：标题、摘要、作者/单位、章节、脚注、参考文献角色是保守候选并保留编号层级；`front_matter_candidate` 不得当成已确认作者名单。
4. **公式与特殊字符**：保留希腊字母、符号与 `<sup>/<sub>` 标记；公式编号留在同一行记录；Symbol 类字体按码位逐字保留并标 `symbol_font_unmapped`，不猜希腊映射；`latex_structural_recovery=not_performed`。
5. **扫描版 PDF 与 OCR**：原生文字不足的页在最终页序中由外部 `PDF_OCR_COMMAND` 识别；成功 OCR 标 `ocr:true`、区域级坐标与未核验转录，原生小碎片保留为 `ocr_superseded`；无 OCR 时如实 `no_text_layer`，正文流不含该页，预览图保留供人工接管。

## 4. 证据化作答

逐条阅读任务要求，答案用任务要求的语言与结构。每个关键事实、数值、表格值、翻译源句和核验结论至少绑定一条证据。

- `reported`：原文直接报告；`inferred`：写明推理链与所依证据；`not_reported`：阅读范围内未报告；`conflict`：材料内部冲突并列出双方定位。
- 无法判断时说明是扫描、损坏、加密、缺页还是证据不足，不给确定答案。
- 数值、单位、上下标、正负号、小数点与范围短线保持原样，不擅自取整或换算。
- `quote` 是证据索引中与所声明 `evidence_id`、页码绑定的逐字短引，最长 300 字符；只允许 NFC、连字展开与空白差异。无关两段的头尾拼接不算证据。
- 参考页级预览核查栏序、表格归属、公式符号与 OCR；无法复核时保留不确定性。

可单独校验引文：

```bash
python "$SKILL_DIR/scripts/evidence.py" \
  --blocks /app/work/evidence-index.jsonl --mode verify \
  --evidence-id p003-l0012 --page 3 --quote "原文逐字短引"
```

## 5. 契约字段与最终化

契约只从实际 `case.json` 的已知别名读取；JSON Schema 以 `properties` 为准，描述符列表读取 `name/key/field/id`。不得把 `$schema`、`required`、`additionalProperties` 或嵌套属性名变成额外顶层答案字段。

复制 `assets/answer.template.json` 为 `/app/work/answer.json` 并填写：`result`（完整任务答案，不用自动摘要代替）、契约字段（顶层与 `contract_output` 同名同步）、`evidence`（可回查证据）、`uncertainty`/`notes`（新增边界与人工接管位置）。若契约把 `evidence` 声明为非数组类型，最终化保留信封顶层声明类型（如字符串定位说明），结构化证据自动改放 `evidence_records` 并照常逐条验证，不丢证据也不违契约。缺失值用类型相容空值并列入 `contract_unresolved`；不要为追求非 null 编造数值。

```bash
python "$SKILL_DIR/scripts/finalize.py" \
  --answer /app/work/answer.json --input /input \
  --work /app/work --output /app/output
python "$SKILL_DIR/scripts/selfcheck.py" \
  --work /app/work --output /app/output --skill-dir "$SKILL_DIR"
```

最终化先写最终 `result.json` 再运行 QA，QA 后不再改写答案。`success` 要求：答案非空、证据通过来源绑定、契约无未解决/类型错误、解析无内容级限制（缺文字层、提取失败、加密、版式歧义、文本损坏等强制 `partial`；后端回退、caption-only 图形、Symbol 字体提示等良性限制不阻塞）。修复 FAIL 后重跑；不要把 WARN 或自检查数当作正确性分数。

## 6. 最终输出

`/app/output/result.json` 至少含：`case_id`、`status`、`status_reason`、`result`、`evidence`、`sources`、`uncertainty`、`changes`、`contract_fields`、`contract_output`、`contract_unresolved`、`artifacts`。`status` 只用 `success|partial|failure`。解析结果位于 `/app/output/parsed/`，附 `qa_report.json` 与 `selfcheck.json`；这些是实际运行产物，不是预制答案。

## 7. 依赖与已声明限制

必需：Python 3.10+ 标准库。后端按可用性自动选择：`pymupdf`、系统 poppler（`pdftotext`/`pdftoppm`）、`pypdf`，三者至少其一；全无则诚实 `failure`。可选：`pdfplumber`（表格增强）、外部 `PDF_OCR_COMMAND`（扫描页 OCR，模板含 `{input_pdf} {page} {output_dir}`）。

当前限制：OCR 是整页区域级结果；章节、段落、题注续行、图形关联与公式识别是启发式候选；不重建合并单元格、不自动续接跨页表格、不做 LaTeX 结构恢复；无 ToUnicode 的 Symbol 字体只保码位不猜映射。所有限制进入报告，不能静默省略。

最小接口示例见 `references/minimal-example.md`；异常矩阵见 `references/failure-modes.md`；QA 定义见 `references/qa-gates.md`；真实验证记录见 `references/validation.md`。
