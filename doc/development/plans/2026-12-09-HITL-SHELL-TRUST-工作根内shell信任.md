# HITL：工作根内 shell 信任免批（HITL-SHELL-TRUST）

**日期：** 2026-12-09（计划起草 2026-12-08 晚）  
**关联：** 晚间联调 DF-SHELL-HITL；对称已完成的 **HITL 写信任**  
**依据：** [`../../records/2026-12-08-晚间联调测试结果.md`](../../records/2026-12-08-晚间联调测试结果.md)

---

## 1. 背景与目标

### 要解决什么

算法 / 写项目 dogfood 时，`write_file` 已可根内免批，但 **`run_shell` 仍一律 `need_approve`**。无人点批准则停在 `waiting_hitl`，全自动「写完再 pytest」不可行（12-08 two_sum 实证）。

### 产品口径（建议，待你确认）

| 条件 | `run_shell` 行为 |
|------|------------------|
| 信任开 + `working_directory`（默认 `.`）经 `resolve_safe` **落在工作根内** + 命令**未**命中硬拒黑名单 | `allow_auto` |
| 信任开 + cwd 出逃 / 无法解析到根内 | `need_approve`（或保持 need_approve；不 hard_deny） |
| 命令命中既有 shell 黑名单 | **仍 `hard_deny`**（与写信任无关） |
| 信任关 | 一律原逻辑：`need_approve`（黑名单除外） |
| `HITL_ENABLED=false` | 全部旁路（不变） |

### 非目标

- 不关闭全局 `HITL_ENABLED`。  
- 不削弱现有 shell **hard_deny** 黑名单。  
- 不解析 command 里的一切路径逃逸（MVP 以 **cwd 在根内** + 黑名单为主；进阶可后续加）。  
- 不默认信任 MCP 调用。  
- 本计划**只写计划→确认后再编码**（本文件确认后开做）。

---

## 2. 现状

| 层 | 行为 |
|----|------|
| `policy.py` · `_SHELL_TOOLS` | 黑名单 → hard_deny；否则 **一律 need_approve** |
| 写信任 | `HITL_TRUST_WORKSPACE_WRITES` 已只管 write/str_replace |
| 执行层 | `run_shell_safe` 已 `resolve_safe(cwd)` |

缺口：缺「根内 cwd + 非黑名单 → allow_auto」的细粒度开关。

---

## 3. 步骤表

### S0 — 口径进知识

| 项 | 内容 |
|----|------|
| **做什么** | 更新 `HITL-工作根写信任.md` 或新页 `HITL-工作根shell信任.md`：写信任 ≠ shell 信任；两开关独立。 |
| **工作目标** | 自学不混淆。 |
| **如何测试** | 文档含对照表。 |

### S1 — 配置

| 项 | 内容 |
|----|------|
| **做什么** | `hitl_trust_workspace_shell: bool = True`（建议默认 **true**，对齐写项目；更保守可 false——确认时拍板）。`.env.example`：`HITL_TRUST_WORKSPACE_SHELL`。 |
| **工作目标** | **能力：** 可回滚。**概念：** 与 `HITL_TRUST_WORKSPACE_WRITES` 并列。**边界：** 不改 MCP。**交给：** S2 |
| **如何测试** | Settings 加载；单测注入。 |

### S2 — 策略

| 项 | 内容 |
|----|------|
| **做什么** | `classify_tool_call` 对 `run_shell`：先黑名单；再若信任开 → 取 `working_directory`（缺省 `.`）`resolve_safe` 成功则 `ALLOW_AUTO`，失败/出逃 → `NEED_APPROVE`；信任关 → `NEED_APPROVE`。 |
| **工作目标** | **能力：** 根内 pytest/echo 免批；危险命令仍硬拒。**I/O：** 与写信任对称的 verdict。**依赖：** S1 |
| **如何测试** | ① 根内 cwd + `python -c "print(1)"` → allow_auto；② `rm -rf /` 类 → hard_deny；③ cwd `../` → need_approve；④ 开关 false → need_approve |

### S3 — 回归 + 文档 + 可选活测

| 项 | 内容 |
|----|------|
| **做什么** | pytest hitl 相关全绿；更新晚间测试结果勾「DF-SHELL 策略已改」；可选再跑 two_sum **无 waiting_hitl**。 |
| **如何测试** | 单测绿；活测 completed 且 step_logs 无 hitl 中断（需 env）。 |

---

## 4. 涉及文件（预计）

| 路径 | 变更 |
|------|------|
| `app/config.py` / `.env.example` | 新开关 |
| `app/hitl/policy.py` | shell 分支 |
| `tests/test_hitl_*.py` 或新建 | 单测 |
| `doc/knowledge/HITL-工作根shell信任.md` | 口径 |
| 待办 / 归档 / 晚间结果 | 回写 |

---

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 根内恶意命令 | 保留 hard_deny 黑名单；默认仍建议本机自用 |
| 与写信任混淆 | 两开关、两知识页 |
| 误放行出逃 cwd | resolve_safe 失败 → need_approve |

回滚：`HITL_TRUST_WORKSPACE_SHELL=false`。

---

## 6. 验收清单

- [ ] S0 知识页  
- [ ] S1 配置默认与 example  
- [ ] S2 单测：根内 auto / 黑名单 deny / 出逃 approve / 开关关  
- [ ] S3 相关 pytest 绿；可选算法题无 waiting_hitl  

---

## 7. 建议口令

1. `同意 HITL-SHELL-TRUST 计划`（或改默认 true/false）  
2. `开始做 S0` / `直接做到 S3 收口`

---

## 8. 状态

**已确认并落地（2026-12-09）**：默认 **`HITL_TRUST_WORKSPACE_SHELL=true`**；S0–S3 收口。
