# 失败模式与诚实处置

| 情况 | 识别 | 处置 |
|---|---|---|
| `case.json` 缺失/损坏 | 严格 JSON 读取失败 | 早落 `failure`；不写任务答案 |
| PDF 缺失/越界/多文件 | 路径不在 `/input`、非文件、多个候选 | 分别记 `material_missing/material_path_invalid/material_ambiguous` |
| 加密 PDF | `doc.needs_pass` | 不解密、不猜内容；`partial + encrypted` |
| 零页 PDF | `len(doc)==0` | `failure + zero_page_pdf` |
| 伪装或损坏 PDF | 打开异常 | `failure + cannot_open_pdf`，保留异常类型 |
| 无文字层扫描页 | 原生字符少于 20 且 OCR 未成功 | 该页不入正文流；`no_text_layer` |
| OCR 失败/超时/空输出 | 返回码、stderr、期限与文本检查 | 保留具体原因；旧 `.txt` 不复用 |
| 栏界竞争 | 多个相近支持度的不同栏界 | 单栏回退；`layout_ambiguous + partial` |
| 乱码字体 | U+FFFD 超阈 | 原样保留；`text_layer_damaged + partial` |
| 后端文本量冲突 | pypdf 页数或字符量差异 | 降级并列页码；不采用其阅读顺序 |
| 表格无法重建 | 后端失败或几何证据不足 | 保留行文本；候选标 unverified；不合并单元格 |
| 图片型表格 | 无文本层但渲染可见 | 保留图/题注；不编造单元格数据 |
| 图形范围不可靠 | 无同栏图形边界或隔着正文 | caption-only；不生成题注宽度伪裁图 |
| 页面/幻灯片渲染失败 | 渲染异常或渲染器缺失 | 写实际失败/not_produced；不生成伪 PNG/PDF |
| 契约字段未解决 | 类型相容空值与 `contract_unresolved` | 保持 partial；不编造数值或文本 |
| 引文 ID/页码不符 | 来源绑定校验 | 修正或删除；success 禁止 |
| 解析子进程异常 | 非零且无新 parse_report | `failure + parse_crashed`；不信任旧报告 |

材料缺失、无法判断和运行失败分别说明。最终 QA 针对已经写出的交付对象执行；失败日志和已有部分产物保留，不能以笼统的“文档不可读”替代可操作定位。
