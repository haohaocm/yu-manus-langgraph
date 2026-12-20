# CLOUD-QWEN：接入阿里云百炼（Chat Completions + Responses API）

## 工作目标

- **做完后**：项目里可以同时使用你贴的两个百炼接口（业务空间 `base_url`：`https://ws-si6iusd64o5tx01d.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，模型 `qwen4-35b-a3b`）：
  1. **Chat Completions（主链路）**：复用现有 `app/llm.py` 的 `build_chat_model()`（底层即 `chat.completions.create`，支持 `stream` 与 `bind_tools`），新增可配置的 `LLM_ENABLE_THINKING` 开关，按需通过 `extra_body={"enable_thinking": ...}` 控制深度思考。
  2. **Responses API（新增接口）**：在 `app/llm.py` 新增 `invoke_responses(...)` 封装（底层调用 `OpenAI.responses.create`），返回结构化的 `reasoning`（推理摘要列表）与 `answer`（最终文本），便于单次深度推理或对比测试调用。
- **本刀边界**：不改动 LangGraph 主图（主图仍走 `ChatOpenAI` + `bind_tools`）；不把你的 API Key 写死进代码（仅通过 `.env` 或环境变量读取）；本刀只做接口封装、集成与双路连通性测试，全量 EVAL-ENG 12 题评测另起 `CLOUD-AB`。

## 步骤表

| 步 | 做什么 | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** Chat Completions 补思考开关 | `app/config.py` 新增 `llm_enable_thinking: bool \| None = None`（`None`=不传，沿用服务端默认；`True`/`False` 写入 `extra_body["enable_thinking"]`）。`app/llm.py` 的 `build_chat_model` 合并 `max_tokens` 与 `enable_thinking` 到 `extra_body`。 | 主链路无需重写即可完整对照示例 1（支持流式、工具调用与思考开关），且兼容本地 vLLM（默认 `None` 不传该字段）。 | 单测：`llm_enable_thinking` 为 `None`/`True`/`False` 时，`build_chat_model().extra_body` 符合预期；与 `llm_max_output_tokens` 同时设置时不互相覆盖。 |
| **T1** 新增 Responses API 封装 | `app/llm.py` 新增 `ResponsesResult` 与 `invoke_responses(prompt, *, enable_thinking=None, settings=None)`：使用 `openai.OpenAI(api_key, base_url, http_client=httpx.Client(trust_env=False))` 调用 `client.responses.create`，提取 `item.type == "reasoning"` 的摘要与 `item.type == "message"` 的文本。 | 完整对照示例 2，集成进 `app/llm.py` 供项目直接调用；沿用 `trust_env=False` 避免本机代理干扰。 | 单测：用假 client 验证 `reasoning` 摘要与 `message` 文本解析正确、`enable_thinking` 参数透传正确。 |
| **T2** 集成冒烟测试（双路真调） | 离线跑 `pytest tests/test_cloud_qwen.py`；再用百炼业务空间 `base_url` + `qwen4-35b-a3b` 实测两路：① `build_chat_model` 流式对话 + `bind_tools` 工具调用；② `invoke_responses("9.9和9.11哪个大？", enable_thinking=True)`。 | 确认两个接口在真实百炼服务上都能正常返回，且无字段报错。 | 离线单测全过；两路真调均拿到正常回复与推理内容（不把 Key 写入仓库文件）。 |

## 进度（12-19）✅ T0～T2 完成

- 默认端点切到百炼业务空间 `qwen4-35b-a3b`（代码默认值 + `.env.local` 覆盖 `.env`，Key 只在 `.env.local`，已 gitignore）。
- 额外：`stream_chat`（原生流式，读 `reasoning_content`，因 LangChain 流式会丢思考）；Responses 解析在 summary 为空时退回 content（百炼实测推理正文在 content）。
- 真调：LangChain 流式 / 工具调用 / 关思考、`stream_chat` 带思考、`invoke_responses` 带推理均通过；EVAL-ENG 单题预跑 `bugfix_off_by_one` 通过，单次约 10.6 万输入 token。
