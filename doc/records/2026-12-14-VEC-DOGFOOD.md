# VEC dogfood（2026-12-14）

**状态：** ✅  
**范围：** 真 bge + VM `manus_vec`；建索引 → 语义检索 → 改文件 path 增量 → 再检索。

## 环境

| 项 | 结果 |
|----|------|
| `ensure_env -StartMissing` | Qwen + bge + 隧道 OK |
| backend | 进程内 `SEARCH_VECTOR_BACKEND=pgvector`（**未**改默认 `.env` 为永久 pgvector） |
| 工作区 | `artifacts/dogfood_vec/`（`mod_a.py` + `notes.md`，`SEARCH_CHUNK_MODE=auto`） |

## 步骤与结果

1. **全量** `build_and_save_hybrid` → PG `count == chunks == 2`  
2. **检索 A**（函数语义）→ top `mod_a.py` score=1.0  
3. **检索 B**（Markdown 标题）→ top `notes.md` score=1.0  
4. **只改** `mod_a.py` 写入 `UNIQUE_TOKEN_9922` → `refresh_hybrid_for_paths(['mod_a.py'])`  
5. **PG**：`notes.md` 的 `chunk_id` 不变；`mod_a.py` content 含新 token  
6. **检索 C** → top `mod_a.py`，`embedding_raw≈0.84`  
7. 清理该 `workspace_id` 行；测后 `stop_env`

## 过程中修复

全量 sync 用 `settings.workspace_root`（相对路径），增量 sync 曾用 **绝对路径**，导致两个 `workspace_id`。  
已修：`default_workspace_id` **统一 resolve** 后再哈希（dogfood 复跑通过）。

## 结论

在 `pgvector` 开启时：建索引入库、hybrid 读 PG、写后 path 增量更新均可工作。日常默认仍建议 `json`，需要时再开本开关。
