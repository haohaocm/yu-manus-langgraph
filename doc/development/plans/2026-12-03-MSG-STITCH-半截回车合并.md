# 开发计划：MSG-STITCH（半截回车多段合并）

> 状态：⏳ **计划保留；实现可延后**（2026-12-03）  
> **更高优：** 待办 **STOP-RUN**、架构项 **INGRESS-PRE**（入图前预处理层；STITCH 若做则挂此层，非必做 LangGraph 节点）  
> 关联：[`QUERY-REWRITE-本仓库落地.md`](../../knowledge/QUERY-REWRITE-本仓库落地.md) · 提纲 [`query归一化与改写缓存-学习提纲.md`](../../knowledge/query归一化与改写缓存-学习提纲.md)  
> 日安排：[`2026-12-03-今日工作安排.md`](2026-12-03-今日工作安排.md)  
> **学习口述（L1/L2）统一周六**；半截体验常可先做**前端校验**，服务端 STITCH 为增强

---

## 1. 背景与目标

### 要解决什么

真人用法里常出现：**一句话没打完就回车**，或连发两三段才凑齐意图。  
当前每次 `/agent/stream`（或 `run`）都会立刻 `invoke` 图；续聊只是再追加一条 `HumanMessage`。结果是：

- 半截话也会进 `query_rewrite → plan_clf → reason`，白跑一轮；
- 多段意图被拆成多次任务，体验差。

**MSG-STITCH** = 在**进图之前**，对同一 `thread_id` 短窗内的多段用户输入做合并，合并成**一条**稳定任务文本后再进 REWRITE。

### 非目标（本计划不做）

- 多轮产品级澄清 UI / `need_clarify` interrupt（属 Cursor 澄清形态，周六学习对照）  
- QR-CACHE（改写结果缓存）  
- 改 CA-8；全网输入法级 IME 合成事件  
- 把 STITCH 塞进 `app/rewrite` 规则当「改写」——职责分离：STITCH=会话/UX，REWRITE=语义整理  

---

## 2. 现状

| 项 | 现状 |
|----|------|
| 入口 | [`app/main.py`](../../../app/main.py) `GET /agent/stream` → [`iter_manus_events`](../../../app/manus.py)；`/stream` 页每次点发送即开 EventSource |
| 续聊 | 同 `thread_id` 已有 checkpoint 时只追加一条 `HumanMessage` |
| REWRITE | `START → query_rewrite`；[`first_user_text`](../../../app/plan/messages.py) 取**首条**真实用户话 |
| 续聊痛点 | 第二轮起 `query_rewrite` 仍读**首条**用户话，新追加内容不参与改写（与 STITCH 同批修） |
| Stop | `/stream` 已有关闭 EventSource；**无**服务端半截缓冲 |

```text
现状：用户段1 → 立刻跑图
     用户段2 → 再跑图（或续聊再追加）

目标：段1(半截) → stitch 缓冲（不跑图）
     段2(+…) → 合并 → 一条文本 → query_rewrite → …
```

---

## 3. 概念冻结（确认计划时默认如下）

| 点 | 约定 |
|----|------|
| 挂载位置 | **进图前**（`iter_manus_events` / `run_manus` 入口），不是图内新节点 |
| 包路径 | `app/session/msg_stitch.py`（新建 `app/session/`）；不进 `app/rewrite/` |
| 半截判定 | **规则**（无 LLM）：过短、明显未完句尾（如以「帮我」「请」「、」「，」结尾且无任务动词/路径）、或显式 `stitch_force_buffer=1` |
| 完整判定 | 规则认为可跑，或客户端 `stitch_flush=1`，或缓冲条数触顶 |
| 缓冲键 | `thread_id`；**无 thread 时**先发临时 id（与现 stream 一致：首包 `start` 带 tid，半截场景要求客户端带上 tid 再续发——见 S2） |
| 合并方式 | 按到达顺序用换行或空格拼接（中文段间优先 `\n`）；合并后再进 REWRITE |
| 超时 | 缓冲超过 `MSG_STITCH_TTL_SEC`（默认 **30**）自动 flush 跑图，避免悬挂 |
| 开关 | `MSG_STITCH_ENABLED` 默认 **true**；单测 conftest 可关 |
| 与 Stop | 关闭流 ≠ 清空缓冲；另提供可选 `stitch_clear=1` 丢弃缓冲 |

**拍板口令建议：**  
`同意 MSG-STITCH；进图前缓冲；默认开；TTL=30；顺带修续聊 latest 用户文本进 rewrite；从 S0 开始`

---

## 4. 步骤表

### S0 — 冻结样例与接口形状

| | |
|--|--|
| **做什么** | 样例表（半截 ≥5、完整直通 ≥5、多段合并 ≥3）；定 Query/函数参数；写清与 REWRITE 顺序 |
| **工作目标** | **能力：** 任何人看到样例就知道何时缓冲、何时跑图。 **概念：** STITCH ≠ REWRITE；缓冲在图外。 **I/O：** `ingest(thread_id, text) -> {action: wait\|run, stitched_text, parts}`。 **边界：** 不做 LLM 判半截。 **关系：** S1/S2 按表实现。 |
| **如何测试** | `tests/fixtures/msg_stitch_samples.jsonl`；评审勾选 |

### S1 — 续聊：REWRITE 读「本轮用户文本」

| | |
|--|--|
| **做什么** | 新增 `latest_user_text(messages)`（跳过 next-step / plan 注入）；`query_rewrite_node` 改为读 latest；`effective_user_task` 仍优先 `query_rewrite_text` |
| **工作目标** | **能力：** 续聊第二轮起改写/分类对着**刚发的话**，不是永远对着第一句。 **概念：** first vs latest。 **边界：** 不改 plan 硬注入逻辑。 **关系：** STITCH 合并后的那一条即本轮 latest。 |
| **如何测试** | 假消息列表：首条 + 工具轮 + 新 HumanMessage → latest 为新句；图测或单测 `test_msg_stitch_s1_latest.py` |

### S2 — 缓冲模块 + 挂到 manus 入口

| | |
|--|--|
| **做什么** | 实现 `msg_stitch`：判定、内存缓冲、TTL flush；`iter_manus_events`/`run_manus` 调用；wait 时 yield/返回 `type=stitch_wait`（含 `thread_id`、已缓冲预览），**不** `graph.stream` |
| **工作目标** | **能力：** 半截不进图；凑齐后一次进图。 **I/O：** 见 S0；配置 `MSG_STITCH_ENABLED` / `MSG_STITCH_TTL_SEC` / `MSG_STITCH_MAX_PARTS`（默认 8）。 **边界：** 进程内 dict（单机）；不做 Redis。 **关系：** 依赖 S0；与 S1 叠加。 |
| **如何测试** | 单测：半截→wait；第二段完整→run 且文本合并；TTL 到期→run；开关 false→行为与现网一致 |

### S3 — `/stream` 可观测 + 无 tid 半截引导

| | |
|--|--|
| **做什么** | FE：展示 `stitch_wait` 卡片；首次半截若尚无 tid，用事件里下发的 tid 写入续聊框，提示「继续补全后发送」；可选发送参数 `stitch_flush` |
| **工作目标** | **能力：** 用户看得出「在等你说完」，且同会话能续补。 **边界：** 不做输入框防抖大改（服务端 TTL 已兜底）。 |
| **如何测试** | `tests/test_fe_opt` 风格：HTML 含 stitch 相关文案/处理；或手工 `/stream` 两步 |

### S4 — 文档收口

| | |
|--|--|
| **做什么** | `doc/knowledge/MSG-STITCH-本仓库落地.md`；待办/归档；更新 QUERY-REWRITE 文「后续」交叉链 |
| **如何测试** | offline：`test_msg_stitch_*.py` 全绿 |

---

## 5. 涉及文件（预计）

| 路径 | 动作 |
|------|------|
| `app/session/msg_stitch.py`、`__init__.py` | 新增 |
| `app/plan/messages.py` | 新增 `latest_user_text`；REWRITE 改用 |
| `app/graph/nodes.py` | `query_rewrite_node` 读 latest |
| `app/manus.py` | 入口接入 stitch；wait 事件 |
| `app/main.py`（`_STREAM_HTML` + query 参数） | stitch_wait UI；flush 参数 |
| `app/config.py` / `.env.example` | 开关与 TTL |
| `tests/test_msg_stitch_*.py`、`fixtures/msg_stitch_samples.jsonl` | 新增 |
| `doc/knowledge/MSG-STITCH-本仓库落地.md` | 新增 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 误判半截 → 用户干等 | 高精规则；TTL 强制 flush；`stitch_flush`；可关开关 |
| 无 thread 连发丢缓冲 | S3：wait 事件回写 tid；文档说明 |
| 多 worker 内存缓冲不共享 | MVP 单进程；文档标明 |
| 续聊改 latest 影响 clf | 单测固定；行为更符合「本轮任务」 |

回滚：`MSG_STITCH_ENABLED=false`；REWRITE 可临时切回 `first_user_text`。

---

## 7. 验收清单

- [ ] 半截不进图；合并后只跑一轮  
- [ ] 完整句默认直通（不无故缓冲）  
- [ ] 续聊 REWRITE 使用本轮用户文本  
- [ ] TTL / flush / 开关可用  
- [ ] `/stream` 可见 stitch_wait  
- [ ] 单测绿 + 知识文  
- [ ] **未**做澄清 UI / QR-CACHE / Redis 缓冲  

---

## 8. 等待确认

请确认后我再开始编码。建议口令：

`同意 MSG-STITCH；进图前缓冲；默认开；TTL=30；顺带修续聊 latest；从 S0 开始`
