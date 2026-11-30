# LangGraph + AI 数据流：学习笔记（LEARN-LG）

> 状态：**LEARN-LG 基础段已收口**（2026-11-30）；日后可按需加深 checkpoint/投影细节  

> 对照代码：`app/graph/build.py`、`nodes.py`、`state.py`、`manus.py`  
> 交叉：[`验证环-本仓库落地.md`](验证环-本仓库落地.md) · [`HITL-DYN-本仓库落地.md`](HITL-DYN-本仓库落地.md) · [`项目组成与LangGraph实现.md`](项目组成与LangGraph实现.md)

---

## 0. 你要学哪些知识（总览）

分两大块，建议按序；每块能口述「本仓库落在哪」再进下一块。

### A. LangGraph 编排（图怎么跑）

| # | 知识点 | 学什么 | 本仓库对照 |
|---|--------|--------|------------|
| A1 | **StateGraph / 节点** | 图 = 节点函数 + 边；节点读 state、返回补丁 | `build_manus_graph`；`reason` / `tools` / `plan` / `replan` / `verify_task` / `summarize` |
| A2 | **State + reducer** | 字段怎么合并；为何 `messages` 用 `add_messages` 追加 | `ManusState` |
| A3 | **普通边 vs 条件边** | 固定下一跳 vs 看 state 选型 | `route_after_reason` / `route_after_tools` |
| A4 | **ReAct 环** | reason ⇄ tools 直到终态 | 有 tool_calls→tools，否则→verify/summarize |
| A5 | **Checkpoint** | 线程如何暂停续跑；thread_id | SQLite checkpointer；`/agent/threads/{id}` |
| A6 | **interrupt / resume** | HITL 如何挂起；`Command(resume=)` | `gate.py` + `iter_manus_hitl_resume` |
| A7 | **流式** | `updates` / `custom`(token) → SSE | `manus.py` → `/agent/stream` |

**A 块自检：** 能口述「tools 后计划步 failed 时怎么进 replan；HITL 拒绝后图为何还能继续」。

### B. AI 数据流（模型怎么吃上下文）

| # | 知识点 | 学什么 | 本仓库对照 |
|---|--------|--------|------------|
| B1 | **role** | system / user / assistant / tool 各干什么 | `SystemMessage` / `HumanMessage` / `AIMessage` / `ToolMessage` |
| B2 | **chat template** | 多轮消息如何拼成模型输入 | 投影 `build_model_context`（近窗+摘要） |
| B3 | **token / 上下文窗** | 为什么不能无限塞历史；截断与投影 | CTX-1；`CONTEXT_MAX_TURNS` |
| B4 | **tool_calls** | 模型不直接执行，只声明要调什么 | reason 产出 → ToolNode 执行 |
| B5 | **因果生成** | 下一 token 依赖已生成前缀；流式即边生成边推 | summarize `token` 事件 |

**B 块自检：** 能说清「系统提示为何和用户问题分开」；「拒绝工具后模型看到的是哪条 ToolMessage」。

### C. 建议阅读顺序（今晚）

1. 本文 §0（本表）→ 打开 `app/graph/build.py` 跟边走一遍  
2. `state.py`（字段含义）→ `nodes.py` 里 `route_after_*`  
3. HITL：`gate.py` 里 `interrupt` 一段  
4. 验证环落地文 §2 架构 + LEARN-LG 交叉表  
5. 自绘一张现图（下方 Mermaid 可改）填进 §1  

---

## 1. 本仓库现图（先抄后改）

```mermaid
flowchart LR
  start([start]) --> need{need_plan?}
  need -->|yes| plan
  need -->|no| reason
  plan --> reason
  reason -->|tool_calls| tools
  reason -->|text / 终态| verify_task
  tools -->|HITL interrupt| hitl[人批]
  hitl -->|resume| tools
  tools -->|failed 且可重规划| replan
  tools -->|继续| reason
  replan --> reason
  verify_task -->|失败| reason
  verify_task -->|通过/关| summarize
  summarize --> end([done])
```

（笔记：在此用自己的话标「评价挂在 tools 内」「HITL 在工具包装层」。）

---

## 2. LangGraph 要点（随学填写）

### 2.1 State / reducer
- **State**：整图共享的一份「黑板」（`ManusState`）。节点被调度执行时**读**当前 state，**返回补丁**；框架合并后得到新 state，再走边。
- 校正：不是「state 长什么样就自动进某节点」，而是 **边/路由函数读 state 字段**（如有无 `tool_calls`、是否 `failed`）决定下一跳。
- **Reducer**：某个字段在「多次更新要怎么合并」。例：`messages` 标注 `Annotated[list, add_messages]` → 节点返回的新消息是**追加**，不是整表覆盖。其它字段默认多为**后者覆盖前者**。

### 2.2 条件边与 replan
- **普通边**：A 跑完固定去 B（如 `replan → reason`）。
- **条件边**：路由函数看 state 选下一节点（如 `route_after_tools`：终态→verify_task；failed 可重规划→replan；否则→reason）。
- 用户理解 ✅。

### 2.3 Checkpoint 与续聊
- **Checkpoint** = 把某次图运行的 state **持久化**（本仓库 SQLite），用 `thread_id` 续聊/恢复。
- 校正：不一定等于「主动中断」；正常跑完也会留快照。中断等待人，主要靠 **interrupt**；续跑靠 resume + 已有 checkpoint。

### 2.4 interrupt（HITL）
- **interrupt**：节点/工具包装里主动挂起，把提案抛给前端，图停在检查点上。
- **resume**：人批准/拒绝后用 `Command(resume=…)` 从断点继续（不是从任务开头重跑）。
- 与 checkpoint 关系：interrupt 要能恢复，通常依赖 checkpoint；checkpoint 本身也可用于多轮对话。

### 2.5 流式 SSE
- 两层：① **节点级**事件（plan/reason/tools/hitl/done）；② **token 级**（本仓库主要是 summarize 边生成边推）。
- 用户理解的「一个 token 一个 token」✅ 针对生成文本；整次 Agent 跑还有节点事件流，不只最终答案。

---

## 3. AI 数据流要点（随学填写）

### 3.1 role → 模板 → token
- 模型侧通常**没有四套独立大脑**，而是把多条 message 按 **chat template（对话模板）** 拼成一长串 token，再因果生成。
- 训练时学过「不同 role 段落含义不同」，推理时靠模板里的特殊标记区分：
  - **system**：全局规矩/人设（高优先级指令，一般不假装成用户话）
  - **user**：当前任务与人类输入
  - **assistant**：模型自己曾说过的话 / 计划中的回复（含 tool_calls 声明）
  - **tool**：工具执行结果，供模型下一轮阅读（失败/拒绝也在这里）
- 拼好后仍是「预测下一个 token」；差别在**上下文里各段被标成什么角色**，以及训练对齐让模型更听从 system、把 tool 当观测而非用户命令。

### 3.2 本仓库投影进 reason 的路径
- reason 不把全历史无脑塞进模型，而用 `build_model_context`（近窗 + 摘要等）再 invoke。

### 3.3 工具结果如何回到下一轮
- tools 写出 `ToolMessage`（含 `error: user rejected…`）→ `add_messages` 追加 → 再进 reason，模型看见失败可换路径。

---

## 4. 口述题（学完能答）

1. `messages` 为什么不能每次整表覆盖？ → 会丢掉历史与 ToolMessage；要用 reducer 追加。  
2. 人拒绝写文件后，下一次 reason 看到什么？会不会直接结束线程？ → 看到拒绝 ToolMessage；默认继续 reason，不杀线程。  
3. 验证环 failed 与 HITL 连拒≥3，为何都能进 replan？差别在哪？ → 都标 failed 走同一路由；触发源分别是业务不合格 vs 人连拒。  
4. `/stream` 的 `token` 事件主要来自哪个节点？ → 主要是 **summarize**。  

---

## 5. 学习进度

| 日期 | 完成 |
|------|------|
| 2026-11-30 | 建提纲；A1–A7/B1～B 口述过关；§4 口述题用户自认能答 → 基础段收口 |
