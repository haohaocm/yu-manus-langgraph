# DEEPSEEK-MODEL：接入 DeepSeek 接口并纳入统一调用逻辑

> 12-20 已用用户 Key 探测通过：`/models` 返回 `deepseek-flash`（DeepSeek-V4.1-Flash）与 `deepseek-v4-pro`（DeepSeek-V4-Pro），均 1M 上下文；两者 tool calling 正常；旧名 `deepseek-chat` / `deepseek-reasoner` 实际都落到 `deepseek-flash`（后者开思考）；余额 ¥27.40。

## 工作目标

- **做完后**：DeepSeek 和现有的 `cloud`（百炼 qwen）、`local`（实验室 Qwen）一样，是一个**模型档案（ModelProfile）**：
  - `LLM_PROFILE=deepseek` 一键让整个 Agent 改用 DeepSeek（`deepseek_pro` 用 Pro 版）；
  - 分级路由里任意档位可指向它，如 `LLM_TIER_HIGH=deepseek_pro`、`LLM_TIER_MID=deepseek`，**调用器 / 图 / 评测代码不改**；
  - 调用统计与评测报告能按 DeepSeek 单价算花费（含缓存命中）。
- **Key 存放**：写入 `.env.local`（已 gitignore）的 `DEEPSEEK_API_KEY`，不进仓库、不在回复里复述。
- **本刀边界**：只走 OpenAI 兼容 Chat Completions；不接它的 Anthropic 兼容接口；`reason` 默认**不开思考**（思考模式 + 工具调用需要把 `reasoning_content` 回传，LangChain 会丢，T0 先验证再决定）。

## 步骤表

| 步 | 做什么 | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** 档案 + 配置 + 单价 | `app/config.py` 加 `deepseek_base_url`（`https://api.deepseek.com/v1`）、`deepseek_api_key`、`deepseek_model_name=deepseek-flash`、`deepseek_pro_model_name=deepseek-v4-pro`、`deepseek_enable_thinking`；`resolve_model_profile` 支持 `deepseek` / `deepseek_pro`；`build_extra_body` 按档案类型发思考开关（DeepSeek 用其自有字段，T0 实测确定）；`app/pricing.py` 录入两款单价（**需你从 DeepSeek 控制台确认价格**）；`.env.local` 写 Key；`.env.example` 加注释样例 | 任何地方传 `profile="deepseek"` 都能拿到可用模型；花费能算 | 单测：两档案字段解析、未知档案仍报错、单价计算；真调：`build_chat_model(profile="deepseek").invoke` 与 `bind_tools` 各一次，`stream_chat` 一次；验证关思考时无 `reasoning_content`、开思考 + 工具多轮是否报错 |
| **T1** 接入路由 + 探测 | `run_eng` 的路由探测改为按当前 `LLM_TIER_*` 实际用到的档案去探（不再写死 local/cloud）；文档给出 3 套推荐档位组合 | 换路由组合只改 `.env`，不改代码 | 单测：`LLM_TIER_HIGH=deepseek_pro` 时 high 任务 reason 走 deepseek_pro；探测列表随配置变化；真跑 1 道 hard 题冒烟 |
| **T2** 评测对照 | `LLM_PROFILE=deepseek` 跑 12 题 × 1；再跑一组「low 本地 / mid deepseek / high deepseek_pro」路由 | 用数据对比 qwen 云端 / DeepSeek / 路由组合的通过率与花费 | 真模型评测（需 `ensure_env` 开本地 vLLM），记录落 `doc/records/` |

请确认后我再开始编码（建议逐步点名，如「完成 DEEPSEEK-MODEL T0」），并请提供或确认 DeepSeek 两款模型的单价（输入 / 缓存命中 / 输出，元每百万 token）。

## 进度

- **T0 ✅**：`deepseek` / `deepseek_pro` 档案（`ModelProfile.thinking_style="deepseek"`，关思考发 `thinking.type=disabled`）；`thinking_body` 统一百炼 / DeepSeek 思考字段，`stream_chat` 同步；`deepseek-flash` 单价按用户截图录入（主表高峰价，`MODEL_PRICING_IDLE_CNY` 空闲价，`period` 参数）；Pro 未录价；Key 写入 `.env.local`。用户要求 **mid/high 默认改为 deepseek**（`llm_tier_mid/high`）。真调：invoke / 两轮工具调用 / 流式 / 统计花费均通过；开思考 + 多轮工具也不报错，但默认仍关。
- **T1 ✅**：`run_eng.route_profiles()` 按 `LLM_TIER_*` 探测实际用到的档案；`route_metrics` 改为非 local 都计云端调用。`tests/test_deepseek_model.py` 8 项通过。
- **T2 ✅**：全 DeepSeek 11/12（¥0.83，reason 步）；本地 + DeepSeek 路由 **12/12**（¥0.93 全部节点，单题 20～40 s）；对照百炼路由 12/12 ¥0.25。记录 [`../../records/2026-12-20-DEEPSEEK-MODEL-T2.md`](../../records/2026-12-20-DEEPSEEK-MODEL-T2.md)。
