# S0-T1 CI-OFFLINE 离线回归验收记录（2026-12-27）

## 1. 变更摘要

- **空工作区 `dim` 边界修复**：`app/search/embed_index.py` 新增 `_safe_embedder_dim()`，空语料（0 chunk）建索引不再因读取未初始化的 `HttpOpenAIEmbedder.dim` 抛 `RuntimeError`；`search_embedding` 遇空索引直接返回 `[]`。
- **离线固定向量与集成闸门**：新增根级 `pytest.ini` 注册 `@pytest.mark.integration`；`tests/conftest.py` 默认关闭磁盘向量缓存（`EMB_CACHE_ENABLED=false`）；`tests/conftest_embed.py` 新增跨进程确定性固定向量 `DeterministicTestEmbedder`（64 维 SHA-256 归一化）与 `require_integration()` / `require_bge_embedder()`（未启用 `RUN_INTEGRATION=1` 时 `pytest.skip` 并列出缺失外部依赖；显式启用却不可用时 `pytest.fail` 报错）。
- **测试分层与隔离**：
  - `tests/test_embed_http_s3.py`、`tests/test_search_embedding.py`、`tests/test_search_hybrid.py`、`tests/test_search_tool.py` 的核心单测全部改用 `tmp_path` 隔离目录 + `DeterministicTestEmbedder`；修复 `test_c_t4_no_hits_friendly` 的 `or` 假绿断言；新增空工作区检索回归用例。
  - 真 bge（5 条）、真 Qwen + MCP（3 条，`tests/test_e2e_live.py`）、真 PostgreSQL pgvector（2 条，`tests/test_pgvector_inc_v4.py`、`tests/test_pgvector_store_v2.py`）共 10 条用例统一归入 `@pytest.mark.integration`。
- **依赖锁定与双平台 CI**：新增 `requirements-lock.txt`（锁定当前已验证版本，对 `pywin32==312` 标注 `sys_platform == "win32"` 兼容 Linux/Windows）；新增 `.github/workflows/ci-offline.yml`（PR/push 自动在 `ubuntu-latest` 与 `windows-latest` 无密钥运行命令 A 与命令 C，集成测试单列为手动 `workflow_dispatch` 作业）。

## 2. 实际验收结果

| 检查项 | 命令 | 结果 | 产物 / 备注 |
|---|---|---|---|
| **命令 A（无密钥离线全量）** | `RUN_INTEGRATION=0 OPENAI_API_KEY="" DEEPSEEK_API_KEY="" VEC_DB_URL="" pytest tests -q -ra --tb=short --junitxml=artifacts/review/results.xml` | **1068 passed, 10 skipped, 0 failed**（75.72s，退出码 0） | `artifacts/review/s0_t1_cmdA.log`、`artifacts/review/results.xml`；10 条跳过全部清晰列出缺失的外部依赖原因 |
| **命令 C（参考答案自检）** | `python -m evals.eng.run_eng --dry-ref --no-save` | **12/12（100%）**（退出码 0） | `artifacts/review/s0_t1_cmdC.log` |
| **显式启用集成测试（无服务）** | `RUN_INTEGRATION=1 VEC_DB_URL="" pytest tests -m integration -q -ra --tb=line` | **7 failed, 3 errors, 0 skipped**（10.50s，退出码 1） | `artifacts/review/s0_t1_integration_fail.log`；所有 10 条均明确报错，无静默跳过 |
| **CI YAML 校验** | `yaml.safe_load('.github/workflows/ci-offline.yml')` | 通过（`jobs: ['offline-core', 'integration-live']`） | 本机验证通过；**未验证项**：GitHub Actions 云端 `ubuntu-latest` 与 `windows-latest` runner 真实执行待推送到远端后触发 |
