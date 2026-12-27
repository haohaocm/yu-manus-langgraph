# S2-T0：IMG-CONTRACT 图文协议开发计划

> 对应总计划：`doc/development/plans/2026-12-26-Harness分阶段开发计划.md`（S2 / T0）

## 一、工作目标

1. **做完后系统能怎样**：建立统一的图文附件数据契约与元数据模型（`AttachmentMeta`：`id`、`kind`/`mime_type`、`width`/`height`、`size_bytes`、`sha256`、`owner_id`、`status`、`thread_id`/`run_id`、`expires_at`、`created_at`）；`POST /agent/run` 升级为 `message`（可空）+ `attachment_ids`（有序、去重且保序）且两者至少一项非空（全空返回 HTTP 422）；支持纯文本、纯图片、图文混合与多图顺序；草稿附件归属当前用户或本地会话，发送时将附件绑定到具体 `thread_id` 与 `run_id` 并防跨归属借用；纯图输入自动生成规范化文本占位描述（仅用于改写、规划、难度分类与日志，不含任何二进制/Base64），避免空文本触发分类器报错；旧客户端只传 `message` 行为 100% 兼容。
2. **本刀边界（故意不做）**：本切片仅建协议契约、内存/元数据草稿绑定与入图/分类防空文本逻辑；不做前端选择/拖放/粘贴 UI（留 `S2-T1`）、不做真实图片二进制上传/解码落盘接口 `POST /attachments`（留 `S2-T2`）、不做 POST SSE 流式端点（留 `S2-T3`）、不把原图送入模型（留 `S2-T4`/`S2-T5`）。

## 二、步骤表

| 步骤 | 做什么（原来逻辑 → 改为何逻辑） | 工作目标 | 如何测试 | 涉及函数 |
|---|---|---|---|---|
| 1 | **原来**：系统无图片附件元数据模型，无草稿归属与发送绑定概念。<br>**改为**：新增 `app/multimodal/contracts.py`（及 `__init__.py`），定义 `AttachmentStatus`（`draft`/`bound`/`deleted`/`expired`）、`AttachmentMeta`、`AttachmentRef`（入图轻引用，不含原图字节/Base64）与线程安全 `AttachmentMetadataRegistry`（登记草稿归属 `owner_id`、校验不过期且未删除、发送时原子校验归属并将有序 `attachment_ids` 绑定到 `thread_id` + `run_id`）；提供 `normalize_multimodal_input(message, attachment_ids)`（校验至少一项非空、保序去重、校验单轮附件数量上限并生成纯图占位文本 `build_attachment_placeholder_text`）。 | 固化跨 API、入图状态、存储与路由共享的图文协议基石，确保多图顺序与归属边界明确。 | 单测覆盖纯文本、纯图片、图文、多图保序、空请求报校验错、过期/已删/跨会话借用被拒、发送后状态从 `draft` 转为 `bound(thread_id, run_id)`。 | `app/multimodal/contracts.py`: `AttachmentMeta`, `AttachmentRef`, `AttachmentMetadataRegistry`, `normalize_multimodal_input`, `build_attachment_placeholder_text` |
| 2 | **原来**：`AgentRunRequest` 强制 `message: str = Field(..., min_length=1)`；`ManusState`、`ShortTermMemory`、`prepare_ingress`、`run_manus` 与难度/任务/规划分类器默认仅接收非空纯文本。<br>**改为**：`AgentRunRequest` 改为 `message: str = ""` + `attachment_ids: list[str] = []` + 可选 `owner_id: str | None = None`，用 Pydantic `model_validator` 校验 `message.strip()` 与 `attachment_ids` 至少一项非空（全空自动返回 HTTP 422）；`ManusState` 与 `SHORT_TERM_KEYS` 增加 `attachment_refs: NotRequired[list[dict]]`（仅轻引用）；`prepare_ingress` 与 `run_manus` 透传并绑定 `attachment_ids`，若为纯图则将有效文本兜底为规范化附件占位说明（如 `[用户发送了 N 张图片附件，未附文字说明]`），使 `classify_difficulty`、`query_rewrite`、`plan_clf`、`HumanMessage` 均不触发空文本错误；`AgentRunResponse` 保留全部既有字段并可选回传有序 `attachment_ids`。 | 打通 `POST /agent/run` 到入图状态与分类器的图文契约，旧纯文本客户端零改动照常工作。 | `TestClient` 覆盖 `POST /agent/run` 空请求返回 422、仅空格+空附件返回 422、纯图成功入图且难度/规则分类不报错、多图顺序在 `state.attachment_refs` 与响应中完全保持、跨归属附件拒绝（403/400）、旧纯文本请求照常通过。 | `app/main.py`: `AgentRunRequest`, `AgentRunResponse`, `agent_run`；`app/runtime/ingress.py`: `IngressContext`, `prepare_ingress`, `build_fresh_invoke_input`, `build_resume_invoke_input`；`app/manus.py`: `run_manus`；`app/graph/state.py`: `ManusState`；`app/context/memory_layers.py`: `SHORT_TERM_KEYS`, `short_term_reset_values`；`app/config.py`: `multimodal_max_images_per_turn` |
| 3 | 新增契约测试套件 `tests/test_image_contract.py` 并运行离线回归验证。 | 锁定图文协议与旧纯文本兼容回归基线。 | `.\.venv\Scripts\python.exe -m pytest tests/test_image_contract.py -q` 及全仓离线回归命令 A（`RUN_INTEGRATION=0`）全绿。 | `tests/test_image_contract.py` |

## 三、等待确认

请确认上述 **S2-T0（`IMG-CONTRACT` 图文协议）** 计划后，我再开始编码（如需调整字段名、边界或希望一次连续推进多步，请直接告知）。
