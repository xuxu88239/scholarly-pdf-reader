# 版式解析规则（与 `parse_pdf.py` 当前实现对应）

## 0. 解析后端链（`backends.py`）

- 选择顺序固定：PyMuPDF → poppler（`pdftotext -bbox-layout` + `pdftoppm`）→ pypdf。每次选择记录全部尝试（`backend_attempts`）；三层全缺才写 `failure`，单层缺失只降级并写 `backend_fallback`。
- PyMuPDF 提供字体名、字号、`flags & 1` 上标、图像/矢量边界与区域裁图。
- poppler 提供词级 bbox：按 `<line>` 父节点或纵向聚类成行，行高×0.78 作字号代理；同一条行内小号且抬升/下沉的词保守标 `<sup>/<sub>`；预览经 `pdftoppm -singlefile`；不提供图形边界，图形一律 caption-only。
- pypdf 只提供页级精度文本（合成行框标 `bbox_synthetic`），阅读顺序即其自身顺序，须以预览核查。
- 加密 PDF：任一后端识别密码需求即写 `partial/encrypted` 并保留尝试记录，不崩溃。

## 1. 栏界与阅读顺序

- 候选行：文本超过 3 字符，宽度小于页宽 72%，高度小于页高 20%，至少 6 行。
- 对行块 x 区间建立文本占用直方图；低占用计数至多为 `max(1, 6% 候选行)`。候选间隙最小宽度为 `max(9pt, 1.2% 页宽)`。
- 从候选间隙组合 2 或 3 栏，检查最小栏宽、每栏支持行数、跨缝行数和 12 个垂直带中的共存情况。优先有充分支持的栏数与间隙，而非固定中线。
- 多个支持度接近但栏界不同的解释触发 `competing_column_starts`，回退单栏并写 `layout_ambiguous`；证据不足的单栏页不一律报错。
- 全宽块为宽度大于页宽 62% 或实质跨越栏缝的块。全宽块切带；带内按栏号、y、x 排序。

## 2. 行文本与角色

`blocks.jsonl` 的 `text` 是权威逐字行文本，`text_markup` 只增加上下标标记。页眉页脚位于顶部/底部 10%，数字归一化后跨页重复至少 `max(2, ceil(30% 页数))`，或纯页码，标为 `role=running`；记录保留但不进正文流。

标题、章节、图注、脚注、参考文献与作者/单位候选由字号、粗体、编号和位置保守分类。`sections.json`、`paragraphs.json` 是结构视图；段落的 `text` 用单空格连接展示，`line_texts` 与行 ID 保留原始依据。

## 3. 表格

- pdfplumber 可用时读取 `find_tables()`、`rows` 和逐格 bbox；失败记录页码、阶段和异常，不丢弃已提取表格。
- 去重同时使用包含关系、重叠与文本相似性，避免只凭框面积误删不同表。
- 几何回退仅在同一检测栏内，要求至少两行、相同列数、列左边界跨行对齐、相邻段有间隔；长句型内容被排除。结果标 `candidate_unverified`。
- `merged_cells` 与 `cross_page_continuation` 为 `not_evaluated`。Markdown 中反斜杠、竖线和换行被转义，但 JSON 文本不变。

## 4. 公式与特殊字符

上标使用 PyMuPDF `flags & 1`；下标使用较小字号与基线位置的保守启发式；poppler 后端用行内词几何作保守 `<sup>/<sub>`。连字在抽取时展开，U+FFFD 原样保留。Symbol 类字体若无 ToUnicode，按码位逐字保留并标 `symbol_font_unmapped`，不猜希腊映射。识别强数学符号、常见数学字符组合和 `F = ma` 等简洁等式，同时以词数和句子形态减少正文误判。公式记录始终是 `text_level_candidate`，`latex_structural_recovery=not_performed`。

## 5. 图与题注

题注正则识别 `Figure/Fig./Table/图/表` 加阿拉伯或罗马编号。`paper-figures.json` 记录识别到的题注起始行，续行不推断。裁图必须有题注同栏的图像或矢量边界支持，并检查中间是否隔着正文；否则只写 caption-only 和原因。裁图与页预览失败均降级，不保留误导性图片。

## 6. OCR

页面原生非空白字符少于 20 时尝试 OCR。`PDF_OCR_COMMAND` 支持 `{input_pdf}`、`{page}`、`{output_dir}`；POSIX 路径经安全引用。每页默认 60 秒，全局默认 120 秒（入口设置），旧 `.txt` 在运行前删除。成功 OCR 在页序分配前合并，原生小碎片标 `ocr_superseded`；OCR 标区域坐标和未核验转录。失败保留返回码、stderr/stdout 摘要或超时原因。

## 7. 质量信号

- `native_line_to_raw_page_char_ratio`：逐行非空白字符数与独立 `get_text("text")` 页文本计数之比；只是计数代理，不声称语义或版式完整性。低于 0.97 降级。
- `reading_flow_char_share`：正文流字符与保留字符之比，低于 0.70 降级。
- pypdf 可用时比较页数和每页非空白字符量，差异大于 15% 降级；不采用其阅读顺序。
- U+FFFD 占比大于 0.002 或数量大于 `max(20, 总字符/2000)` 时降级。
