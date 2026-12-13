# CHUNK-AST 夹具

- 主文件：`large_structured.py`（约 **1719** 行 / **52471** 字节）
- 函数：`feature_alpha_001` … `feature_alpha_060`（标记 `CHUNKAST_MARKER_XXX`）
- 类：`ServiceBeta01` … `ServiceBeta12`（标记 `CHUNKAST_CLASS_XX`）
- 须 &lt; `SEARCH_MAX_FILE_BYTES`（默认 512000）；当前 **52471**。

## 复现

```powershell
.\.venv\Scripts\python.exe scripts\gen_chunk_ast_fixture.py
```

## 对照预期（步骤 1 实现后）

- **行窗**（window=40）：同一函数的 `MARKER begin/end` 可能落在不同 chunk。
- **AST**：每个 `feature_alpha_*` 宜整块出现在单一 chunk（或明确记录边界策略）。

工作区副本：`artifacts/agent_workspace/chunk_ast_fixtures/`（供 Agent 检索自测）。
