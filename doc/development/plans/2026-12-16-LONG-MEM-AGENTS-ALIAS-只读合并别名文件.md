# LONG-MEM-AGENTS-ALIAS：只读合并 AGENTS.md / CLAUDE.md

> **状态：** ✅ **T0～T2 已收口**
> **日期：** 2026-12-16  
> **总册：** [`2026-12-15-LONG-MEM-NEXT-后续切片.md`](2026-12-15-LONG-MEM-NEXT-后续切片.md) 刀 E  
> **知识：** [`../../knowledge/LONG-MEM-跨会话记忆.md`](../../knowledge/LONG-MEM-跨会话记忆.md)

---

## 工作目标

做完后：打开外来仓时，只要工作根有 **`AGENTS.md`** 或 **`CLAUDE.md`**（含 `claude.md` 等大小写变体），reason 旁的 `[long_mem]` 就能看到这些约定。本仓规则真源仍是 **`agent.md`**；「记住」继续只写 `agent.md` 的 Auto。别名文件默认只读、不改写。

本刀边界：

- 只读工作根两个别名文件，不扫子目录里的 `CLAUDE.md`（NEST 仍只认各层 `agent.md`）
- 不把别名文件改成本仓写入真源
- 不调 LLM 做合并/去冲突
- 仍服从 `LONG_MEM_PROMPT_MAX_CHARS` 截断

优先级：`agent.md` Human > Auto > 别名只读（先 `AGENTS.md`，再 `CLAUDE.md`）。与 `agent.md` 字面重复的别名行丢掉，避免灌爆。

---

## 步骤

### T0 — 发现并只读加载别名文件

| 项 | 内容 |
|----|------|
| **做什么** | 在 `app/context/long_mem/` 增加别名发现：工作根下按大小写不敏感找 `AGENTS.md` / `CLAUDE.md`，读全文；缺文件跳过，不创建 |
| **工作目标** | **能力：** 调用方能拿到「存在哪些别名文件 + 正文」。<br>**输入/输出：** workspace 根 → `[{name, path, text}]`。<br>**边界：** 不写盘；不出工作根沙箱。 |
| **如何测试** | 单测：仅有 `CLAUDE.md` / 仅有 `AGENTS.md` / 都没有；Windows 下 `claude.md` 也能找到。`pytest tests/test_long_mem_alias.py -q` |

### T1 — 合并进 `[long_mem]` 注入块

| 项 | 内容 |
|----|------|
| **做什么** | `format_reason_block` 在 `agent.md` 规则之后追加别名段（如 `[long_mem.alias path=AGENTS.md]`）；去重；剩余预算给别名；开关默认开 |
| **工作目标** | **能力：** 只有别名文件时 reason 块仍非空且含约定正文；与 `agent.md` 并存时本仓规则在前、别名在后，总长不超帽。<br>**边界：** 「记住」路径不写别名文件；开关 `LONG_MEM_ALIAS_ENABLED`（建议默认 true）。 |
| **如何测试** | 仅 `AGENTS.md` 时 `format_reason_block` 含该正文；`agent.md` + `AGENTS.md` 时 Human 规则出现在别名之前；故意灌很长别名仍被截断。可顺带断言 reason 控制块识别。 |

### T2 — 文档与回归

| 项 | 内容 |
|----|------|
| **做什么** | 知识页补一句别名只读合并；待办/归档；回归现有 long_mem 单测 |
| **工作目标** | 口径可复述；旧测不红。 |
| **如何测试** | `pytest tests/test_long_mem_alias.py tests/test_long_mem_v1.py tests/test_long_mem_nest.py -q` |

---

## 建议顺序

1. 确认本计划（已确认：做完 T0～T2）  
2. T0～T1 编码（已完成）  
3. T2 收口（已完成）
