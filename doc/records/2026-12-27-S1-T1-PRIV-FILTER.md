# 验收记录：S1-T1 PRIV-FILTER 敏感数据处理

- **日期**：2026-12-27
- **计划**：`doc/development/plans/2026-12-27-S1-T1-PRIV-FILTER敏感数据处理.md`
- **基线提交**：`ef2883c`（叠加 `S1-T0`）

## 一、实现要点

1. **统一敏感数据过滤与纯本地门禁（`app/security/privacy_filter.py`）**
   - 定义五大独立管控出口 `PrivacyChannel`：`index`（检索入库）、`model_input`（进模上下文）、`outbound`（云端外发）、`log`（事件日志/Trace/投影导出）、`memory`（长期记忆），配套独立配置开关（`PRIVACY_FILTER_ENABLED`、`PRIVACY_REDACT_*`、`PRIVACY_LOCAL_ONLY`、`PRIVACY_ALLOW_CLOUD_IMAGES`）。
   - **复用 `FS-SCOPE`**：`is_path_blocked_for_channel` 直接调用 `path_sandbox.read_path_deny_reason`，并补充屏蔽 `.env.*` 敏感环境文件（保留 `.env.example`/`.sample`/`.template`）。
   - **多规则文本脱敏**：`redact_text` / `redact_payload` / `redact_messages` 识别并替换 PEM 私钥块、数据库连接串密码、Bearer 头、OpenAI/DeepSeek `sk-...`、GitHub PAT、AWS Key、Slack/Google 令牌、JWT 及常见敏感键值（`API_KEY`/`SECRET_KEY`/`PASSWORD` 等）为 `[REDACTED:<rule>]`，同时避免误伤代码变量与占位符。
   - **图片外发单独授权**：`check_image_outbound_authorization` 确保外部云端模型不会因文本许可自动放行图片，须单独授权（或持有效绑定凭证），纯本地模式一律拒绝。
   - **纯本地模式零外发**：`is_local_profile` 校验档案为 `local` 且 `base_url` 为环回地址；`ensure_profile_allowed` 在 `PRIVACY_LOCAL_ONLY=true` 时拦截一切外部/云端档案并抛出 `PrivacyViolationError`，防止伪装本地域名或静默云端降级。

2. **五大出口全量接入**
   - **检索入库**（`app/search/chunking.py`）：`iter_corpus_files`、`iter_scoped_files`、`chunk_file` 跳过 `FS-SCOPE` 禁读文件并在切块前脱敏文本，保证 BM25/向量索引及落盘 `chunks.json` 零明文。
   - **进模与外发 + 纯本地门禁**（`app/graph/nodes.py`、`app/routing/tiers.py`、`app/routing/invoker.py`、`app/llm.py`）：`reason`、`summarize`、`TierInvoker`、`stream_chat`、`invoke_responses` 发模前按本地/外发出口脱敏；纯本地模式下 `tier_to_profile` 锁定 `local`，`build_chat_model` / `TierInvoker.model_for` / `stream_chat` / `invoke_responses` 在发请求前强阻断外部调用。
   - **事件日志与投影导出**（`app/context/events.py`、`app/context/dump.py`）：`EventLog.add` 与 `dump_projected_messages` 落盘前按 `LOG` 通道递归脱敏。
   - **长期记忆**（`app/context/long_mem/store.py`）：`append_auto_rules`（`agent.md`）与 `append_preferences`（`preferences.md`）写入前按 `MEMORY` 通道脱敏。

## 二、验收结果

| 验收项 | 命令 | 结果 |
|---|---|---|
| S1-T1 专项测试 | `RUN_INTEGRATION=0 .\.venv\Scripts\python.exe -m pytest tests/test_privacy_filter.py -q` | **6 passed, 0 failed**（3.05s） |
| 全仓离线回归（命令 A） | `RUN_INTEGRATION=0 .\.venv\Scripts\python.exe -m pytest -q` | **1115 passed, 10 skipped, 0 failed**（143.65s） |

## 三、验收项逐条对照

- 放入 8 类假令牌与 `.env`/`.env.production`/`.ssh/id_rsa`/`*.pem`/`*.key` 禁读样本，扫描 `chunk_workspace`、落盘 `chunks.json`、模型请求体（`reason`/`summarize`/`TierInvoker`/`stream_chat`/`invoke_responses`）、Trace `.jsonl`、投影导出 `.json` 与长期记忆 `agent.md`/`preferences.md`，全部 **0 明文残留**。
- `PRIVACY_LOCAL_ONLY=true` 下 `low`/`mid`/`high` 路由全部锁定 `local`，显式云端调用在发出请求前抛 `PrivacyViolationError`，**外部请求计数严格为 0**。
- 图片外发单独授权校验验证本地放行、云端默认拒绝、开开关但未单独授权要求 `ask`、显式授权或有效绑定凭证才放行、纯本地模式恒拒绝。
