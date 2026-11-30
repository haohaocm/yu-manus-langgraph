# 完备投影怎么学（学生向）

> 计划：[`plans/2026-11-26-CTX-1-完备投影与上下文工程.md`](plans/2026-11-26-CTX-1-完备投影与上下文工程.md)  
> 落地知识：[`../knowledge/完备投影-本仓库落地.md`](../knowledge/完备投影-本仓库落地.md)  
> 代码：`app/context/`  
> **状态：A～F 已完成**

## 一分钟版

- **近窗**：最近 K 个 Turn 的原文。  
- **摘要**：更早 Turn 的压缩（规则先挂上；hybrid 攒批再 LLM）。  
- **可回查**：Pointer 记下 path，需要时 `read_file`。

## 已完成学习顺序

1. **A** `segment_turns` / `split_recent_older`  
2. **B** `Pointer` / `build_pointers`  
3. **C** `advance_rolling_summary`（rules / hybrid）  
4. **D** `build_model_context` 接入 `reason`  
5. **E** 假模型按 path 读回密钥  
6. **F** dump + 文档

## 和大厂对应

| 概念 | Cursor / Harness |
|------|------------------|
| 真相源 | session log / 文件 |
| 投影 | deriveMessages / 进窗历史 |
| 可回查 | Summary + recoverable source |

调试：设 `CONTEXT_DUMP_PROJECTION=true`，打开 `artifacts/projection_dumps/` 看本轮模型实际输入。
