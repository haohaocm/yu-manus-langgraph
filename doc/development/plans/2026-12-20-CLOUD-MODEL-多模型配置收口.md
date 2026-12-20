# CLOUD-MODEL：多模型 Profile（配置档案）收口

## 工作目标

- **做完后**：在 `Settings` 里同时维护两套模型配置（`cloud`：阿里云百炼 `qwen4-35b-a3b`；`local`：实验室 vLLM `Qwen2.5-32B-AWQ`），通过一个开关 `LLM_PROFILE=cloud|local` 即可一键切换，不再手动改 3～4 行环境变量；同时为后续 `MULTI-AGENT-ROUTE`（简单走本地、复杂走云端）提供「按 profile 名取客户端」的能力。
- **评测可追溯**：`EVAL-ENG` 报告（JSON + Markdown）记录本次运行的 `llm_profile`、`model`、`base_url`（脱敏，不含 Key），对比本地与云端数据时一目了然。
- **本刀边界**：不改 LangGraph 路由逻辑（多模型协同路由留给 `MULTI-AGENT-ROUTE`）；不改 `.env` / `.env.local` 里的 Key 存放方式；不跑全量真模型评测（留给 `TASK-EVAL` / `CLOUD-AB`）。

## 步骤表

| 步 | 做什么 | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** Profile 配置与解析 | `app/config.py` 新增 `ModelProfile`（含 `name`/`base_url`/`api_key`/`model_name`/`enable_thinking`/`context_window`/`max_output_tokens`）、`llm_profile: str = "cloud"`，以及 `local_*` / `cloud_*` 字段（`cloud_*` 默认回落到现有 `openai_*` / `model_name`，完全向后兼容）；新增 `resolve_model_profile(settings, profile=None) -> ModelProfile`。 | 一键切换 `LLM_PROFILE=cloud\|local`，同时允许代码显式传 `profile="local"` 或 `profile="cloud"` 取对应配置。 | 单测：`llm_profile="cloud"` / `"local"` 各自解析出正确端点与模型；显式传 `profile` 覆盖默认值；未知 profile 抛 `ValueError`；老配置（只设 `OPENAI_*`）仍正常工作。 |
| **T1** 客户端工厂支持按 Profile 构建 | `app/llm.py`：`build_chat_model(settings=None, *, profile=None)`、`stream_chat(..., profile=None)`、`invoke_responses(..., profile=None)` 均通过 `resolve_model_profile` 解析目标模型；`local` profile 不传 `enable_thinking`（避免 vLLM 报错）。 | 业务和后续路由层只需传 `profile="local"` 或 `profile="cloud"` 即可拿到对应客户端。 | 单测：同一份 `Settings` 下分别用 `profile="cloud"` 与 `profile="local"` 构建 `ChatOpenAI`，验证 `base_url`、`model_name`、`extra_body` 互不串扰。 |
| **T2** 评测报告记录 Profile + 离线验收 | `evals/eng/run_eng.py`（`_probe_qwen` 与启动日志）和 `evals/eng/report.py`（报告元数据与 Markdown 首行）记录 `llm_profile`；补充 `.env.example` 示例；跑离线单测。 | 评测报告明确标注模型档案，方便后续 `CLOUD-AB` 与路由对比。 | `pytest tests/test_cloud_model.py tests/test_cloud_qwen.py tests/test_eval_eng.py -q` 全过；可选对 `cloud` 做 1 次单句冒烟确认不回归。 |

## 进度（12-20）✅ T0～T2 收口

- T0：`app/config.py` 新增 `ModelProfile`、`llm_profile`、`local_*` 字段与 `resolve_model_profile()`。
- T1：`app/llm.py` 的 `build_extra_body` / `build_chat_model` / `stream_chat` / `invoke_responses` 支持按 `profile` 构建，`local` 不带 `enable_thinking`。
- T2：`evals/eng/run_eng.py` 与 `report.py` 记录并展示 `llm_profile`；更新 `.env.example`；67 条离线单测全过。
