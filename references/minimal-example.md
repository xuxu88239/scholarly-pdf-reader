# 最小调用示例（仅说明接口，不是正式案例结果）

## 示意输入

`/input/case.json`：

```json
{
  "case_id": "demo-001",
  "output_contract": {
    "type": "object",
    "properties": {
      "answer": {"type": "string"},
      "page": {"type": "integer"}
    }
  }
}
```

`/input/task.md`：`总结本文方法并给出页码证据。`  
`/input/reference/paper.pdf`：实际待解析 PDF。

## 调用

```bash
SKILL_DIR=/skills/weekly-skill
mkdir -p /app/work /app/output
python "$SKILL_DIR/scripts/sk_entry.py" --skill-dir "$SKILL_DIR" \
  --input /input --work /app/work --output /app/output
python "$SKILL_DIR/scripts/search_evidence.py" --work /app/work
```

Agent 阅读实际任务、解析报告与证据后，编写 `/app/work/answer.json`：

```json
{
  "result": {
    "answer": "这里填写由实际 PDF 支持的方法总结，而非此示例文字。",
    "page": 3
  },
  "evidence": [{
    "evidence_id": "p003-l0012",
    "page": 3,
    "bbox": [72, 180, 540, 195],
    "kind": "text",
    "quote": "替换为实际证据索引中的逐字短引",
    "locator": "page 3, bbox [72, 180, 540, 195]"
  }]
}
```

上述 ID、页码、bbox 与引文都只是字段形态示例，不能复制到真实运行。随后执行：

```bash
python "$SKILL_DIR/scripts/finalize.py" --answer /app/work/answer.json \
  --input /input --work /app/work --output /app/output
python "$SKILL_DIR/scripts/selfcheck.py" --work /app/work \
  --output /app/output --skill-dir "$SKILL_DIR"
```

示意输出的外层形态为：

```json
{
  "case_id": "demo-001",
  "status": "partial",
  "result": {"answer": "实际作答", "page": 3},
  "answer": "实际作答",
  "page": 3,
  "contract_output": {"answer": "实际作答", "page": 3},
  "evidence": [],
  "uncertainty": [{"kind": "example_only", "detail": "示例未运行真实 PDF"}],
  "changes": []
}
```

这里特意使用 `partial`，因为空证据不能通过成功门。真实运行若证据、契约与 QA 全部通过，`finalize.py` 才会写 `success`。普通解析不生成 PPT。
