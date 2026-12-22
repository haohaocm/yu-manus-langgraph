# SEARCH-CORPUS-CAP：仓库索引排除评测临时目录

## 工作目标

- 整仓建索引（`semantic_search` / hybrid 检索用的 chunk 索引）不再把评测与 pytest 的临时目录切进去，`test_b1_repo_corpus_smoke_print` 恢复通过。
- 检索结果不再被评测副本「污染」：12 题评测每跑一次就复制一份题目仓库，同名代码会大量重复命中。
- 块数上限 `search_max_chunks` 由 8000 调到 **20000**（用户 2026-12-21 确认「排除 + 调大」两个都做），给真实项目留余量。
- 本刀边界：**不**改切块算法，**不**删除磁盘上的评测产物；去重与重启复用向量另立 EMB-CACHE，外部删改同步另立 IDX-RECONCILE。

现状（离线统计，2026-12-21）：总计 10026 块；`artifacts/eval_eng_runs` 3849 块（370 个运行目录），`pytest-of-hhcm/*` 612 块；全仓 41% 的块文本完全重复。

## 步骤表

| 步骤 | 做什么 | 工作目标 | 如何测试 | 状态 |
|---|---|---|---|---|
| T0 | `search_ignore_dirs` 默认追加 `eval_eng_runs,pytest-of-*`，忽略列表支持 `*` 通配；`search_max_chunks` 默认 20000；忽略判定改为只看**相对扫描根**的路径（修复根之外上级目录名误命中）；同步 `.env.example` | 整仓块数降到约 5600 | `pytest tests/test_search_scope.py`；离线复数块数 | ✅ 10026 → **5573**；离线单测 865 通过（9 个失败均为 bge 未启动） |
| T1 | 真 bge 回归：`ensure_env` 后跑 `test_b1_repo_corpus_smoke_print` 与检索相关单测 | 超限失败消失 | `pytest tests/test_search_embedding.py tests/test_search_hybrid.py tests/test_search_tool.py tests/test_embed_http_s3.py tests/test_search_idx_ws_s3.py -q` 全绿；结束跑 `stop_env` | ✅ **26 passed**（38 分 44 秒）；整仓 5573 块建索引成功，「path sandbox rejects escape」前 5 名全是真源码 / 文档、无评测副本 |

## 观察

- 耗时大头是多个用例各自对整仓 5573 块从零 embedding（每次都不复用），bge 收到上千次请求 → 佐证 EMB-CACHE 的必要性。

注意：若本机 `.env` 里显式设置了 `SEARCH_IGNORE_DIRS` / `SEARCH_MAX_CHUNKS`，会覆盖默认值，需要在 `.env` 里同步修改（Agent 不读取 `.env`）。
