# LONG-MEM：跨会话长期记忆

> **状态：** **V0～V4 收口**（规则快路径 + 结束偏好 + 真模型烟测）  
> **计划：** [`../development/plans/2026-12-14-LONG-MEM-P0-跨会话长期记忆.md`](../development/plans/2026-12-14-LONG-MEM-P0-跨会话长期记忆.md)  
> **代码：** `app/context/long_mem/`

---

## 1. 和 MEM-LAYERS 的分工

| 层 | 范围 | 真源 |
|----|------|------|
| ShortTerm / Session / RunLog | **同一 `thread_id` 内** | checkpoint / 晋升 / event log |
| **LONG-MEM** | **跨 thread / 跨天** | 工作根 Markdown 文件 |

口诀：**会话记忆管本对话框；长期记忆管换对话框还要记得的规则与偏好。**

---

## 2. 两套文件（V0 固化）

| 文件 | 路径 | 写什么 | 谁写（后续刀） |
|------|------|--------|----------------|
| **`agent.md`** | `{WORKSPACE_ROOT}/agent.md` | **规则**（约定、硬约束） | 人 → Human；Agent 快路径 → Auto |
| **`preferences.md`** | `{WORKSPACE_ROOT}/preferences.md` | **偏好**（语气、习惯等） | 结束节点 LLM 更新（V3） |

**不用** `README.md` 当记忆真源。

### `agent.md` 分区

```markdown
# Agent rules
（可选前言）

## Human
（人手写）

## Auto
（Agent 追加；V2）
```

---

## 3. API（V0 + V1）

| 符号 | 作用 |
|------|------|
| `agent_md_path` / `preferences_md_path` | 绝对路径 |
| `parse_agent_md_sections` / `render_agent_md` / `ensure_agent_md_skeleton` | 分区 |
| `load_long_mem(workspace)` → `LongMemSnapshot` | 只读加载；缺文件不报错、不创建 |
| **`LongMemory`** | 按工作根 **cache**；`refresh` / `get` / `ensure` / `format_reason_block` |
| `refresh_long_mem_on_ingress` | 挂在 `prepare_ingress` 开跑刷新 |
| `format_long_mem_reason_block` | reason 旁 `[long_mem]` 截断块 |

配置：`LONG_MEM_PROMPT_MAX_CHARS`（默认 4000；`0`=不注入）。

配置：`LONG_MEM_RULES_FASTPATH_ENABLED`（V2 快路径开关）。

### V2 开跑规则快路径

```text
match_remember_rules_intent（启发式）
  → extract_rules_with_llm（JSON：rules + only_remember）
  → LongMemory.append_auto_rules → agent.md ## Auto
  → only_remember 则 run_manus / 流式早退（不进主图）
```

逻辑集中在 **`LongMemory.maybe_remember_rules`**。

---

## 4. V3 / V4

| 刀 | 内容 |
|----|------|
| **V3** | `persist_run`：LLM 抽偏好 → `preferences.md`；取消跳过；`LONG_MEM_PREFS_ON_PERSIST_ENABLED` |
| **V4** | 真模型：记规则早退 + 偏好落盘 | [记录](../records/2026-12-14-LONG-MEM-V3-V4.md) |

### 后续增强（已进待办，非本版）

| 代号 | 方向 |
|------|------|
| LONG-MEM-MID | 中途「记住」 |
| LONG-MEM-NEST | 子目录按需加载 |
| LONG-MEM-HITL / PRUNE | 写入确认、去重清理 |
| LONG-MEM-CHAT / VEC | 聊天档案检索；条数大后再向量化 |

详见 [`../development/待办清单.md`](../development/待办清单.md)。
