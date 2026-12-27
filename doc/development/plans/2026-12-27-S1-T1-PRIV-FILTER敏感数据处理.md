# S1-T1：PRIV-FILTER 敏感数据处理开发计划

> 对应总计划：`doc/development/plans/2026-12-26-Harness分阶段开发计划.md`（S1 / T1）

## 一、工作目标

1. **做完后系统能怎样**：复用 `FS-SCOPE` 敏感路径黑名单，按 **检索入库（`index`）、进模上下文（`model_input`）、云端外发（`outbound`）、日志/Trace/导出（`log`）、长期记忆（`memory`）** 5 个出口独立控制敏感数据过滤：禁读文件不进索引，文本中的密钥/令牌/私钥/连接串密码统一脱敏为 `[REDACTED:<rule>]`；图片外发到外部模型须显式单独授权（不随文本默认放行）；开启纯本地模式（`PRIVACY_LOCAL_ONLY=true`）后禁止任何云端降级或外部模型调用，外部请求计数严格为 `0`。
2. **本刀边界（故意不做）**：不实现图片上传存储与多模态协议（留给 S2-T0～T4，本刀先提供图片外发单独授权校验函数与开关）；不做容器隔离执行器（留给 S1-T2/T3）。

## 二、步骤表

| 步骤 | 做什么（原来逻辑 → 改为何逻辑） | 工作目标 | 如何测试 | 涉及函数 |
|---|---|---|---|---|
| 1 | **原来**：系统只有 `path_sandbox.read_path_deny_reason` 用于单次读工具，没有跨出口敏感过滤、文本脱敏、图片外发授权校验或纯本地外发禁令。<br>**改为**：新增 `app/security/privacy_filter.py` 与配置开关，定义 `PrivacyChannel`（5 出口）、`redact_text` / `redact_payload` / `redact_messages`、`is_path_blocked_for_channel`（复用 `FS-SCOPE` 并补 `.env.*` 非样例文件）、`check_image_outbound_authorization`、`is_local_profile` / `ensure_profile_allowed`。 | 形成单一、可配置的隐私与脱敏模块，5 个出口可分别开关且默认开启保护。 | 单测覆盖主流令牌/私钥/JWT/DB 密码/KV 脱敏、禁读样本判定、图片未单独授权拦截与纯本地拒外发。 | `app/security/privacy_filter.py`: `PrivacyChannel`, `redact_text`, `redact_payload`, `redact_messages`, `is_path_blocked_for_channel`, `check_image_outbound_authorization`, `ensure_profile_allowed`；`app/config.py`: `Settings` |
| 2 | **原来**：`iter_corpus_files` / `iter_scoped_files` / `chunk_file` 仅按 glob/ignore 扫文件，未复用 `FS-SCOPE` 跳过敏感文件，也未对切块文本脱敏。<br>**改为**：扫描与切块阶段复用 `is_path_blocked_for_channel(INDEX)` 跳过禁读文件（`.env`/`.ssh`/`*.key`/`*.pem` 等），并在切块前用 `redact_text(INDEX)` 脱敏文本，确保 BM25 与向量索引及落盘块文件无明文。 | 检索索引零禁读样本、零明文凭据。 | 工作区放入假 `.env`、`.ssh/id_rsa` 与含假令牌的 `.py`/`.md`，建索引后扫所有 chunks 与检索结果均无明文。 | `app/search/chunking.py`: `chunk_file`, `iter_corpus_files`, `iter_scoped_files` |
| 3 | **原来**：`reason` / `summarize` / `TierInvoker` / `llm.py` 原样发送消息给模型，路由在开启纯本地需求时仍可能按 `mid`/`high` 调云端档案。<br>**改为**：`make_reason_node`、`make_summarize_node`、`TierInvoker` 与 `app/llm.py` 在发模前按本地/外发出口调用 `redact_messages` / `redact_text`；`tier_to_profile` 在纯本地模式锁定 `local`，`ensure_profile_allowed` 在发起外部调用前直接阻断并抛 `PrivacyViolationError`。 | 进模请求与云端外发无明文凭据；纯本地模式下外部请求计数严格为 0。 | 注入假模型与计数器，验证发送给模型的消息无明文；开 `PRIVACY_LOCAL_ONLY=true` 跑 `low`/`mid`/`high` 路由与直接云端调用，断言外部请求数为 0。 | `app/graph/nodes.py`: `make_reason_node`, `make_summarize_node`；`app/routing/tiers.py`: `tier_to_profile`；`app/routing/invoker.py`: `TierInvoker`；`app/llm.py`: `build_chat_model`, `stream_chat`, `invoke_responses` |
| 4 | **原来**：`EventLog`、投影导出 `dump_projected_messages`、长期记忆 `append_auto_rules`/`append_preferences` 原样落盘。<br>**改为**：`EventLog.add`、`dump_projected_messages` 按 `LOG` 通道脱敏；`LongMemory` 写入 `agent.md` 与 `preferences.md` 前按 `MEMORY` 通道脱敏。 | Trace/事件日志、投影导出文件与长期记忆磁盘文件均无明文凭据。 | 跑一轮含假令牌的输入/工具输出/记忆写入，扫描 `.jsonl`、`projection.json`、`agent.md`、`preferences.md` 断言零明文。 | `app/context/events.py`: `EventLog.add`；`app/context/dump.py`: `dump_projected_messages`；`app/context/long_mem/store.py`: `append_auto_rules`, `append_preferences` |
| 5 | 新增 `tests/test_privacy_filter.py`，跑专项 + 全量离线回归并归档验收记录。 | 验证 S1-T1 全部验收指标达标且全仓零回归。 | `pytest tests/test_privacy_filter.py -q` 与 `RUN_INTEGRATION=0 pytest -q` 全绿。 | `tests/test_privacy_filter.py`；`doc/records/2026-12-27-S1-T1-PRIV-FILTER.md` |
