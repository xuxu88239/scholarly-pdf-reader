# QA 门禁（`qa_gate.py`）

FAIL 必须修复或降级为诚实部分结果；WARN 需记录原因。parse 模式下 PPT 项为 SKIP，不会因未制作无关幻灯片而失败。

| ID | 判据 | 失败级别 |
|---|---|---|
| Q01 | `result.json` 存在且为 JSON object | FAIL |
| Q02 | `case_id` 与 `/input/case.json` 一致且非空 | FAIL |
| Q03 | `status ∈ {success,partial,failure}` | FAIL |
| Q04 | 契约字段顶层/`contract_output` 双存在且类型匹配 | FAIL |
| Q05 | 非 success 时有 uncertainty | WARN |
| Q06 | evidence 条目为 object，ID 唯一且非空 | FAIL |
| Q07 | 页码为正整数且不越界 | FAIL |
| Q08 | bbox 四数合法 | FAIL |
| Q09 | quote 非空且不超过 300 字符 | FAIL |
| Q10 | quote 绑定声明 ID/页码并可回查；有证据但索引缺失也失败 | FAIL |
| Q11–Q21 | 可选 PPT 页数、证据映射、备注、视觉、图片台账、真实预览与当前 PPTX 哈希 | FAIL/WARN |
| Q22 | 变更记录非空 | WARN |
| Q23 | 输出无凭据类或缓存类文件 | FAIL |
| Q24–Q26 | 可选 PPT 的复核确认、空话与时长 | WARN |
| Q27 | success 必须有非空答案、有效证据且无未解决契约字段 | FAIL |
| Q28 | success 与 `parse_report.status=success` 一致 | FAIL |
| Q29 | success 时最终目录保留 document、blocks 与 evidence index | FAIL |

最终化先落盘再 QA；QA 不改写结果。`pass/warn/skip/fail` 是结构检查计数，不是科研正确性分数。
