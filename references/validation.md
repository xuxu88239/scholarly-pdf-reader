# 真实验证记录

只记录本机实际执行结果；不预写测试通过数，不外推到平台固定案例，不使用或声称正式案例成绩。

## 2026-12-03 本地回归（11/11 通过）

夹具为 `tests/make_fixtures.py` 现场生成的真实 PDF（双栏论文、5×4 网格表格、扫描件、加密件），带已知真值，**不是正式案例**。默认解释器未安装 PyMuPDF，主路径实际走 poppler 后端；PyMuPDF 2.2 路径经独立环境变量启用。

| 测试 | 实际结果 |
|---|---|
| poppler 双栏 | 左栏 12 句全部先于右栏 12 句；页眉/页脚 `role=running` 排除正文；`0.05 eV` 逐字保留；`E = mc <sup>2</sup>` 几何上标；题注、参考文献、脚注正确候选；栏数判定 2 |
| PyMuPDF 全功能 | 37 块、图形边界裁图成功；Symbol 字体行标 `symbol_font_unmapped`，状态如实 partial |
| 复杂表格 | 几何回退重建 5×4 网格：表头 Condition/Alpha/Beta/Gamma、16 个单元格文本与逐格 bbox 全部正确；表后散文未并入；Markdown 视图同步生成 |
| 扫描件 | 0 正文块、`no_text_layer` 显式标注、不编造内容、页面预览保留 |
| 加密件 | `partial/encrypted`，无崩溃 |
| 端到端 | sk_entry → 真实作答（绑定 `0.05 eV` 行证据）→ finalize：`success`，QA 0 FAIL，契约字段全部解析 |
| 确定性 | 两次解析的 `document.md`、`blocks.jsonl` 字节一致 |
| 检索 | `search_evidence.py --query "0.05 eV"` 命中并带上下文 |
| 缺 PDF | 入口诚实 `failure`，`result.json` 保留原因 |
| 契约类型冲突 | 契约声明 `evidence: string` 时，顶层按声明类型交付，结构化证据移至 `evidence_records` 并照常逐条验证（15/15 verbatim），QA 0 FAIL；finalize 重复运行不累积重复条目；带 BOM 的 case.json/task.md 可读 |

## 2026-12-03 代理级 baseline 对照

同一合成双栏夹具、同一 4 问任务：未加载 Skill 的全新代理与严格按本 Skill 执行的全新代理各跑一轮。两侧要点均答对；差异集中在证据机器绑定（6 条手写定位 vs 15 条 ID/bbox/逐字引用）、结构产物留存、Symbol 行不猜映射、限制结构化与可重复性。详见 `reports/reading01-ab-report.md`（工作区，不随包交付）。

## baseline 对照（同一合成双栏夹具实测）

对照工具为 `pdftotext` 默认阅读顺序（基础 Agent 最常直接用到的命令），指标见 `tests/comparison-report.json`：

| 指标 | baseline | 本 Skill |
|---|---|---|
| 24 个栏内标记恢复 | 24 | 24 |
| 双栏阅读顺序正确 | **否** | **是** |
| 页眉混入正文流 | **是** | **否** |
| 结构化产物（章节/表格/公式/段落/证据索引/题注） | 0 | 6 类 |
| 结果可回指页码+区块+证据 ID | 否 | 是 |
| 解析限制显式记录 | 否 | 是 |

该对照只说明此夹具上的可测差异；不合成总分，不代表正式案例增益。

## 已知限制（声明而非隐瞒）

OCR 为整页区域级结果；章节/段落/题注续行/图形关联/公式识别为启发式候选；不重建合并单元格与跨页续表；不做 LaTeX 结构恢复；无 ToUnicode 的 Symbol 字体只保码位。pdfplumber 与 pypdf 在本机缺失，相应增强与交叉校验路径标记 `unavailable` 而非失败。

## 与上一版（Attempt 129513，评测 failed）的关键差异

上一版把 PyMuPDF 声明为必需依赖，解析器在无 PyMuPDF 环境下直接 `failure`；本版后端链（pymupdf → poppler → pypdf）任一层缺失只降级不崩溃，并完整记录尝试。本机默认解释器恰好无 PyMuPDF，以上全部 poppler 结果即为该风险场景的真实演练。
