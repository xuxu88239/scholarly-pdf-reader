# result.json 输出契约

## 固定信封

```json
{
  "case_id": "...",
  "status": "success|partial|failure",
  "status_reason": "...",
  "result": {},
  "evidence": [],
  "sources": [],
  "uncertainty": [],
  "changes": [],
  "notes": [],
  "contract_fields": [],
  "contract_unresolved": [],
  "contract_output": {},
  "artifacts": []
}
```

## 字段发现与类型

识别 `output_contract`、`outputContract`、`result_contract`、`expected_output`、`output_fields`、`required_fields`、`output_schema`、`answer_schema` 等实际别名。JSON Schema 使用顶层 `properties`；字段描述符列表读取 `name/key/field/id`；紧凑映射支持字符串类型名。不会递归扁平化嵌套对象，也不会把 `$schema`、`required`、`additionalProperties` 当答案字段。

每个声明字段同时位于顶层与 `contract_output`。最终值必须符合 `string/integer/number/boolean/array/object` 声明。未解决字段使用类型相容空值并写入 `contract_unresolved`，状态保持 `partial`；不得为填空而编造。`finalize.py` 会同步 `result` 中与契约同名的键。

## 证据条目

```json
{
  "evidence_id": "p003-l0012",
  "page": 3,
  "bbox": [72, 180, 540, 195],
  "kind": "text",
  "role": "body",
  "quote": "原文逐字短引",
  "locator": "page 3, bbox [72, 180, 540, 195]",
  "ocr": false,
  "coordinate_precision": "line",
  "verification": {"state": "verbatim"}
}
```

## 最终化顺序

Agent 写 `answer.json` → `finalize.py` 合并答案和契约字段 → 来源绑定引文 → 决定 success/partial/failure → 原子写最终 `result.json` → 对同一对象运行 QA。QA 后不改写答案。

## 禁写内容

不写预制正式案例答案、测试成绩、自评分、白板、伪造运行日志、Token/凭据或开发机个人路径。

## 交付位置

`/app/output/result.json`、`qa_report.json`、`selfcheck.json` 与 `/app/output/parsed/`。本版不含幻灯片分支；如任务要求其他格式，在 `result` 内说明并保留解析产物。
