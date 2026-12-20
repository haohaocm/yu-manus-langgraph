# LONG-MEM-PRUNE-P2b：过期标记与误桶告警

> **状态：** ✅ T0～T2 已完成；`pytest tests/test_long_mem_prune.py` 19 passed  
> **日期：** 2026-12-17  
> **总册：** [`2026-12-15-LONG-MEM-PRUNE-去重与冲突审计.md`](2026-12-15-LONG-MEM-PRUNE-去重与冲突审计.md) P2 其余

## 工作目标

做完后：调用现有全量 `prune_workspace_long_mem` / `LongMemory.prune` 时，报告里能看到：

1. **过期**：Auto / preferences 里带 `[YYYY-MM-DD]` 且超过阈值天数的条目；
2. **误桶**：`preferences.md` 里像规则、或与 `agent.md` 正文重复的条目。

本刀边界：只进报告。不删过期条、不改 Human、不把误桶自动搬到 `agent.md`。写入后的轻量 prune（P2a）仍只压重复，不跑这两项。不改图节点。

## 步骤

### T0 — 过期扫描进报告

| 项 | 内容 |
|----|------|
| **做什么** | 从 bullet 抽出日期；超过 `LONG_MEM_EXPIRE_DAYS`（默认 30；`0`=关闭）则记入报告 |
| **工作目标** | 人能看见「哪些条可能过期」；文件内容不变 |
| **如何测试** | `pytest tests/test_long_mem_prune.py -q -k expire` |

### T1 — 误桶告警进报告

| 项 | 内容 |
|----|------|
| **做什么** | 扫描 preferences：与 agent.md 正文相同，或含 pytest/pathlib/必须/禁止 等规则向标记 → `misbucket` |
| **工作目标** | 再出现「规则写进偏好」时 prune 报告能点出来；不自动搬迁 |
| **如何测试** | `pytest tests/test_long_mem_prune.py -q -k misbucket` |

### T2 — 开关、知识页、回归

| 项 | 内容 |
|----|------|
| **做什么** | `LONG_MEM_P2B_AUDIT_ENABLED`；知识页补 P2b；跑 prune 单测 |
| **工作目标** | 关闭开关时报告这两栏为空；旧 P0/P1 测仍绿 |
| **如何测试** | `pytest tests/test_long_mem_prune.py -q` |

当轮点名 **完成 P2b**，按上表编码，不再等二次确认。
