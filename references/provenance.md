# 开放作品借鉴与改造记录

本 Skill 在自研流水线上，吸收了以下 GitHub 公开作品的**可核验规则思路**；未复制其正式案例答案、测试成绩或运行日志。

| 来源仓库（公开） | 借鉴点 | 在本 Skill 中的改造 |
|---|---|---|
| `Lbwstudy/bohrium-skills` | 五轴可测审计；引文三态回查；契约 12 别名发现；三类失败分开；U+FFFD 降级阈值 | `selfcheck.py` 的 `audit`（只报样本量，`correctness.measured=false`）；`evidence.py` 的 verbatim/normalised/unverified；`contract.py`；`failure-modes.md` |
| `12345432133/bohr-scientific-pdf-evidence-reader` | 稳定 ID `p003-l0012`；双栏 left/right/cross_mid 判据；OCR 命令模板 | `parse_pdf.py` 的 evidence_id、`page_layout()`、`run_ocr()` |
| `Ayin1999/pdf-layout-reader-skill` | 左边界聚类推栏缝；带内阅读顺序；页眉页脚跨页重复率；`<sup>/<sub>` 保真；`text_capture`/`flow_share` 双信号 | `parse_pdf.py` 的 `page_layout`、`order_page`、`classify_running`、`extract_lines` 与 `parse_report.json.quality` |
| `CFZWzsc/bohr-p4-product-arena-08-3027d350` | 证据三要素；契约键顶层双写；先落骨架再填；渲染不可用写 `not_produced` | `references/evidence-discipline.md`；`contract.py.ensure_contract_fields`；`sk_entry.py` 早落 `result.json`；后端预览失败如实降级 |
| `bestwishCT/bohrium-weekly-contest-4-skills`（09-学术 PPT/01、02-文献阅读/01） | 每页一个可证主张；表格只称候选 | 表格候选规则保留在 `parse_pdf.py` 与 `references/parse-rules.md`；幻灯片部分已随 deck 分支移除 |
| `WJLGraph/universal-ppt-skills` | 机器门禁思路；论文原图优先与 sha256 台账；禁语扫描 | `qa_gate.py` 的 parse 门禁；`figures.json` 的 sha256 记录；`common.py.is_generic_title/is_banned_phrase`（保留供 QA 复用） |
| `ablikimeli/paper2ppt-skill` | 外部调用 timeout/fallback；连字与 UTF-8 抽取 | `run_ocr` 的 timeout 与降级；`clean_extraction()` 连字展开；`backends.py` 的子进程期限 |

## 上一版已完成的二次改造（保留）

1. 默认流程解析优先，含 `search_evidence.py` 与 `finalize.py`。
2. 栏缝推断改为文本占用间隙与垂直共存判据；含段落、章节、前置信息候选和统一证据索引。
3. 引文规范化不删除标点，且强制绑定声明的证据 ID 与页码；跨行只重建连续正文流。
4. 契约发现为 JSON Schema/描述符感知，不递归制造伪字段；含类型校验和未解决字段清单。
5. OCR 在页序分配前合并，具有路径引用、旧输出清理和双重期限；表格、裁图与质量信号均为保守候选及显式失败记录。
6. 最终 QA 检查已经落盘的交付对象。

## 本机 nature-skills 精华的吸收

| 本机 Skill | 借鉴点 | 在本 Skill 中的体现 |
|---|---|---|
| `nature-reader` | 按输入形态路由（可选文字 PDF / 扫描件 / 其他）；source-map 先行；只按任务读取相关证据；缺页与低置信区域如实标注 | `backends.py` 的后端路由与能力声明；`blocks.jsonl`/`evidence-index.jsonl` 的权威行记录优先于任何结构视图；`search_evidence.py` 的按需检索；`no_text_layer`、`symbol_font_unmapped` 等显式标注 |
| `nature-paper-trans` | 每页处理结果记录为 pass/issue/unknown 式状态；页序不可错；检查记录落盘；不自动重试修补 | `parse_report.json` 的逐页不确定性、预览失败与 OCR 状态；严格页序的证据 ID；`qa_report.json`/`selfcheck.json` 落盘；失败页不静默重排 |

## 本次重做（相对上一版 paper-evidence-deck）

1. **去掉硬依赖**：解析后端改为 PyMuPDF → poppler → pypdf 的可回退链并记录全部尝试；上一版 `pymupdf_unavailable` 直接 failure，是正式评测失败的头号风险。
2. poppler 后端新增词级 bbox 成行、行高字号代理与几何 `<sup>/<sub>`；pypdf 后端明确 `page` 精度与合成行框。
3. 新增 Symbol 字体诚实标注（`symbol_font_unmapped`）：无 ToUnicode 时保留码位与字体名，不猜希腊映射。
4. 删除 PPT/deck 分支，固定案例预算全部留给解析与作答。
5. 最终化与 QA 引入良性限制清单：后端回退、caption-only 图形、Symbol 提示不阻塞 `success`；缺文字层、提取失败、加密、版式歧义、文本损坏仍强制 `partial`。
6. 入口预算收紧：解析 180 秒、OCR 120 秒，给 Agent 作答留出余量。

当前开发环境完成了 11 项真实回归：默认解释器（无 PyMuPDF）走 poppler 后端解析现场生成的双栏 PDF（栏序、页眉页脚、上下标、题注、参考文献、脚注），PyMuPDF 后端全功能路径，5×4 网格表格几何重建，扫描件诚实 `no_text_layer`，加密件 `partial/encrypted`，入口→作答→最终化到 `success`，契约 `evidence` 类型冲突的 shadow 处理与重复最终化幂等，重复运行字节一致，检索 CLI，缺 PDF 诚实 failure，以及 baseline（pdftotext 默认顺序）与本 Skill 的可测对照（见 `validation.md`）。这些是本地合成夹具结果，不代表平台固定案例表现，未使用或声称正式案例成绩。
