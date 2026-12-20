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
挂载：每次用户消息进入 `run_manus` / `iter_manus_events` 时，在进主图前调用（见 `app/manus.py`）。

### 「中途记住」口径（MID-M0 证实，2026-12-15）

| 说法 | 含义 | 现状 |
|------|------|------|
| **中途 / 续聊记住** | 同一会话里**后发的一条用户消息**含「请记住…」（新一轮 `run`，可带同一 `thread_id`） | **已由 V2 覆盖**：每轮开跑都会再调 `maybe_remember_rules`。回归：`tests/test_long_mem_mid.py` |
| **同一次 SSE 里插嘴** | 一轮流式还没结束，再塞一句用户话 | **未做**（要改前端/协议；非 MID 主缺口） |
| **每句话都写长期记忆** | 无触发也写 | **不做**（与 P0 口径相反） |

因此 MID 后续重点是：**去重、可观测、可选结束补漏**，而不是再挂一套「图内中途写入」主路径。  
细计划：[`../development/plans/2026-12-15-LONG-MEM-MID-中途记规则.md`](../development/plans/2026-12-15-LONG-MEM-MID-中途记规则.md)。

### MID-M1（去重 + 可观测）

| 项 | 行为 |
|----|------|
| **去重** | `append_auto_rules` 按条文正文（忽略日期前缀/大小写）去重；全重复 → `reason=all_duplicates`，`written=False` |
| **step_logs** | 触发时写入 `long_mem_rules : written=… reason=…` |
| **API / SSE** | `long_mem_rules_written`、`long_mem_rules_reason`；流式另有 `type=long_mem_rules` 事件 |
| **M2 结束补漏** | **不做**（用户判断：主路径设计好则不必依赖补漏） |

### NEST（子目录按需加载）

| 刀 | 行为 |
|----|------|
| **N0** | `resolve_agent_md_chain(focus)`：只算祖先链路径 |
| **N1** | `load_agent_md_layers` + `format_reason_block(focus=…)`：按链读盘，reason 块分段 `path=`；焦点 `.` 时行为与旧版兼容 |
| **N2** | 工具/shell **成功**后写 `long_mem_focus_dir`；reason 用该焦点走 N1 链 |

偏好仍仅工作根 `preferences.md`。「记住」默认仍写根 Auto。

### ALIAS（只读合并外来约定文件）

工作根若有 `AGENTS.md` / `CLAUDE.md`（大小写不敏感，如 `claude.md`），`format_reason_block` 在 `agent.md` 规则之后追加 `[long_mem.alias path=…]`。  
只读、不写这些文件；子目录里的同名文件本刀不扫。与 `agent.md` 字面重复的行丢掉。开关：`LONG_MEM_ALIAS_ENABLED`（默认 true）。  
计划：[`../development/plans/2026-12-16-LONG-MEM-AGENTS-ALIAS-只读合并别名文件.md`](../development/plans/2026-12-16-LONG-MEM-AGENTS-ALIAS-只读合并别名文件.md)。

---

## 4. V3 / V4

| 刀 | 内容 |
|----|------|
| **V3** | `persist_run`：LLM 抽偏好 → `preferences.md`；取消跳过；`LONG_MEM_PREFS_ON_PERSIST_ENABLED` |
| **V4** | 真模型：记规则早退 + 偏好落盘 | [记录](../records/2026-12-14-LONG-MEM-V3-V4.md) |

### 后续增强（NEXT 计划已切刀）

边界与验收口径：[`../development/plans/2026-12-15-LONG-MEM-NEXT-后续切片.md`](../development/plans/2026-12-15-LONG-MEM-NEXT-后续切片.md)

| 代号 | 方向 |
|------|------|
| LONG-MEM-MID | 中途「记住」（M0～M1 已收口） |
| LONG-MEM-NEST | 子目录按需加载（N0～N2；N3 不做） |
| LONG-MEM-HITL | **不做**（写入前批准） |
| LONG-MEM-PRUNE | ✅ **P0～P1 + P2a 写后去重 + P2b 过期/误桶报告** |
| LONG-MEM-AGENTS-ALIAS | ✅ 只读合并工作根 `AGENTS.md` / `CLAUDE.md` 进 `[long_mem]` |
| LONG-MEM-CHAT / VEC | 聊天档案检索；条数大后再向量化（另册/后置） |

### PRUNE（去重 + 冲突审计）

- **P0** 共用键：`normalize_mem_line_key`；`prune_auto_rules` / `prune_preferences` / `LongMemory.prune`  
- **只压** Auto / preferences 重复；**不改 Human**；支持 `dry_run`  
- **P1** `detect_line_conflicts`：同主题「必须」vs「禁止」→ `conflicts`（不调 LLM、不因冲突删条）  
- **P2a（已做）**：`LONG_MEM_PRUNE_ON_WRITE`（默认 true）——写入 Auto/偏好成功后只压重复，不跑冲突扫描  
- **P2b（已做）**：全量 prune 报告过期条（`LONG_MEM_EXPIRE_DAYS`，默认 30；`0`=关闭）与偏好误桶（规则向标记或与 `agent.md` 同正文）。只报告，不删过期、不搬迁、不改 Human。开关 `LONG_MEM_P2B_AUDIT_ENABLED`。写入后轻量 prune 仍不跑 P2b。

详见 [`../development/待办清单.md`](../development/待办清单.md)。
