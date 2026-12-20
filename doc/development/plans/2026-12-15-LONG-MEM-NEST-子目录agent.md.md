# LONG-MEM-NEST：子目录 `agent.md` 按需加载

> **状态：** ✅ **N0～N2 全部完成**（2026-12-15）  
> **日期：** 2026-12-15  
> **总册：** [`2026-12-15-LONG-MEM-NEXT-后续切片.md`](2026-12-15-LONG-MEM-NEXT-后续切片.md) 刀 B  
> **前置：** LONG-MEM P0（根 `agent.md` + `LongMemory`）；MID 已收口（写入仍默认写**根** Auto，除非本刀另定）  
> **产物：** `nest.py`（chain / layers / focus_*）；`format_reason_block(focus=)`；tools→`long_mem_focus_dir`；`tests/test_long_mem_nest.py`  

---

## 1. 背景与目标

### 要解决什么

大仓里模块很多时，若只在仓库根放一份 `agent.md`，局部约定（如 `pkg/auth/` 专用规则）要么塞进全局撑爆 token，要么根本没法按目录隔离。

**NEST**：允许在子目录放 `agent.md`，但**只有当 Agent 的工作上下文「落在该目录作用域」时才加载**，与根文件合并进 reason 的 `[long_mem]` 块；**禁止**启动时递归扫全树。

### 非目标

- 启动 / ingress 全树 `**/agent.md` 灌入  
- 改 `preferences.md` 为多级（偏好仍工作根一份，除非另册）  
- 自动把「记住」写到最近子目录（本刀默认**仍写根 Auto**；子目录写入另开刀或 N3 可选）  
- 与代码 VEC-DB 混桶  
- 符号链接逃出 `WORKSPACE_ROOT`

---

## 2. 现状

| 已有 | 行为 | NEST 缺口 |
|------|------|----------|
| `agent_md_path(workspace_root)` | 只认根 `agent.md` | 无子路径 |
| `load_long_mem` / `LongMemory.refresh` | 只加载根 + 根 preferences | 无作用域 |
| `format_reason_block` | 根规则/偏好截断进模 | 需合并子规则并标路径 |
| 工具 path / `run_shell` cwd | 相对工作根 | **可作「当前焦点」信号**，但尚无统一「焦点目录」状态 |

---

## 3. 实现思路（白话 + 技术）

### 3.1 核心模型：根永远在 + 祖先链按需

```text
WORKSPACE_ROOT/
  agent.md                 ← 全局，始终可进模（仍受字数帽）
  preferences.md           ← 仍仅根（本刀不动）
  pkg/
    agent.md               ← 仅当焦点在 pkg/ 或其子路径时加载
    auth/
      agent.md             ← 焦点在 auth/ 时：根 + pkg + auth
```

**生效集合** = 从工作根到「焦点目录」的路径上，每一级若存在 `agent.md` 则加载（由浅到深）。  
例：焦点 = `pkg/auth/foo.py` 所在目录 → 试读：

1. `{root}/agent.md`  
2. `{root}/pkg/agent.md`  
3. `{root}/pkg/auth/agent.md`  

不存在的级别跳过；**不**去读 `pkg/other/agent.md`。

### 3.2 「焦点目录」怎么定（本刀约定）

状态里增加或推导一个 **`long_mem_focus_dir`**（相对工作根的目录，默认 `"."`）：

| 优先级（建议） | 信号 | 说明 |
|----------------|------|------|
| 1 | 显式（可选） | 用户/工具设焦点；本刀可先不做 API |
| 2 | **本 run 最近一次成功的文件类工具 path** | `read_file` / `write_file` / `str_replace` / `list_dir` 的目录 |
| 3 | **`run_shell` 的 working_directory** | cwd 解析后的目录 |
| 4 | 默认 | 工作根 `.` → 只加载根 `agent.md` |

实现要点：在 tools 节点或统一 path 钩子里，把「最后触达的安全相对目录」写入 state（出逃 path 忽略）。

### 3.3 加载与进模

1. `resolve_nested_agent_md_paths(root, focus_dir) -> list[Path]`：只沿祖先链，**O(深度)**，禁止 glob 全树。  
2. 每个文件用现有 `parse_agent_md_sections`；缺文件不报错。  
3. `format_reason_block` 扩展：按路径分段，例如：

```text
[long_mem]
## agent.md (.)
...
## agent.md (pkg/auth)
...
```

仍受 `LONG_MEM_PROMPT_MAX_CHARS` 总帽；超限时优先保留**更深（更贴近焦点）**的段，或根+最深各留预算（确认时二选一，建议：**根保底配额 + 剩余给最深**）。

### 3.4 写入（记住规则）

本刀默认：**`append_auto_rules` 仍只写根 `agent.md`**，避免「记到哪一层」产品歧义。  
子目录文件以**人手写 / 模块约定**为主；若要「记住写到焦点目录」→ 列为 N3 可选，默认关。

### 3.5 安全

- 所有候选 path 必须 `resolve_safe` 在 `WORKSPACE_ROOT` 内  
- 焦点若出逃 → 回退 `.`  
- 不做 follow symlink 出根（与现有沙箱一致）

---

## 4. 步骤表

### N0 — 作用域解析纯函数 + 单测

| 项 | 内容 |
|----|------|
| **做什么** | `resolve_agent_md_chain(root, focus_rel) -> list[rel_path]`；非法/出逃回退 |
| **工作目标** | **能力**：给定焦点，稳定算出要读哪些 `agent.md`，且绝不扫全树。<br>**边界**：不读盘也可先只算路径列表；读盘在 N1。 |
| **如何测试** | 单测：`focus=pkg/auth` → `["agent.md","pkg/agent.md","pkg/auth/agent.md"]`；`focus=.` → 仅根；`../逃逸` → 仅根或报安全回退 |

### N1 — 加载合并 + `format_reason_block` 分段

| 项 | 内容 |
|----|------|
| **做什么** | `load_long_mem` / `LongMemory` 支持按焦点加载链；reason 块带路径标题；字数帽策略落地 |
| **工作目标** | **能力**：焦点在子目录时模型能看见局部规则；在根外时看不到无关模块规则。<br>**关系**：ingress `refresh` 仍可先只刷根；reason 调用时带当前 focus（来自 state）。 |
| **如何测试** | tmp 树：根与 `pkg/agent.md` 不同条文；focus `.` 块中无 pkg；focus `pkg` 两者都有且含路径标记 |

### N2 — 焦点写入 state（工具钩子）

| 项 | 内容 |
|----|------|
| **做什么** | 文件工具 / shell cwd 成功后更新 `long_mem_focus_dir`；reason 使用该字段 |
| **工作目标** | **能力**：Agent 读了 `pkg/x.py` 后，后续 reason 自动带上 `pkg/agent.md`。<br>**边界**：不改工具对外契约；出逃不更新焦点。 |
| **如何测试** | 图或节点级：mock 一次 `read_file("pkg/a.py")` 后 focus 为 `pkg`；format 块出现子规则 |

### N3 —（**不做**）记住写入焦点目录

| 项 | 内容 |
|----|------|
| **原设想** | 开关：`LONG_MEM_RULES_WRITE_TO_FOCUS`；开则 Auto 写到焦点层 `agent.md` |
| **用户判断（2026-12-15）** | **不做**；「记住」继续只写根 `agent.md`，避免记到哪一层说不清 |
| **处理** | 不实现；子目录 `agent.md` 以人手写模块约定为主 |

---

## 5. 涉及文件（预计）

| 路径 | 用途 |
|------|------|
| `app/context/long_mem/nest.py`（新）或 `paths.py` | 祖先链解析 |
| `app/context/long_mem/load.py` / `store.py` | 按链加载；format 分段 |
| `app/graph/nodes.py` 或 tools 包装 | 更新 focus |
| `app/graph` state 定义 | `long_mem_focus_dir` |
| `tests/test_long_mem_nest.py` | N0～N2 |
| `doc/knowledge/LONG-MEM-跨会话记忆.md` | NEST 节 |

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 焦点乱跳导致规则抖动 | 只在成功工具后更新；同 run 内可「只加深不乱跳」策略（可选） |
| token 仍爆 | 总帽 + 根保底 |
| 误扫全树 | API 禁止 glob；单测断言调用次数/路径集合 |
| 子目录写入搞乱模块 | N3 默认关 |

回滚：关 `LONG_MEM_NEST_ENABLED`（建议新开关，默认 **true** 或 **false**——确认时定；建议默认 **true** 但无子文件时行为与今日完全一致）。

---

## 7. 验收清单

- [x] N0：无全树扫描；祖先链 O(深度)；逃逸回退（单测绿）  
- [x] 焦点在根外模块时看不到该模块 `agent.md`（N1）  
- [x] 焦点进入后可见，且块内带路径（N1）  
- [x] 出逃 focus 安全回退（N0）  
- [x] 默认「记住」仍写根（未做 N3）  
- [x] 知识文 NEST 节 + 待办  
- [x] N2：工具/cwd 自动更新焦点（`long_mem_focus_dir`）  

---

## 8. 等待确认

请确认：

1. 焦点信号优先级（工具 path / shell cwd）是否同意；  
2. 字数帽：根保底 + 剩余给最深，是否同意；  
3. N3 子目录写入默认不做，是否同意；  
4. 确认后点名（如「做 N0」或「做 N0+N1」）。  

**请确认后我再开始编码。**
