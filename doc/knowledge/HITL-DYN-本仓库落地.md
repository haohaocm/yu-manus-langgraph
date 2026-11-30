# HITL-DYN：本仓库落地（总览）

> 状态：**D0～D6 已收尾**（2026-11-30）  
> 计划：[`../development/plans/2026-11-30-HITL-DYN-动态风险与拒绝恢复.md`](../development/plans/2026-11-30-HITL-DYN-动态风险与拒绝恢复.md)  
> 预习：[`HITL-DYN-学习提纲.md`](HITL-DYN-学习提纲.md) · CA-6 基线：[`../records/2026-11-26-CA-6-HITL-S1至S4.md`](../records/2026-11-26-CA-6-HITL-S1至S4.md)  
> **许可 vs 正确性：** 对照 [`验证环-本仓库落地.md`](验证环-本仓库落地.md)

---

## 1. 解决什么

在 CA-6「写/shell 人工确认」之上：

1. **MCP / 未知动态工具**也能按风险分级（不只写死三个本地工具名）  
2. **提案对人可读**（内层工具名 + 参数摘要）  
3. **连续拒绝**可升格走现有 replan，并用尽后停止  

**非目标：** 重做 HITL UI；用 LLM 当唯一风险裁判；完整 MCP 沙箱；只读泄密过滤（见 **PRIV-FILTER**）。

---

## 2. 许可 vs 正确性（必读）

| | **HITL（本项）** | **验证环（VERIFY）** |
|--|------------------|----------------------|
| 问什么 | **能不能做**（副作用许可） | **做对没有**（业务合格） |
| 时机 | 工具**执行前** `interrupt` | 工具**执行后**评价 / 可选收工门禁 |
| 人/自动 | 人批或规则 hard_deny / allow | 规则（+可选 llm_judge）；默认不弹人 |
| 失败后 | 拒 → ToolMessage → reason；连拒≥3 → failed→replan | 评价失败重试；满次 → failed→replan |
| 共用 | 都可走到 `route_after_tools` → **replan** | 触发源不同：人拒 vs 业务不合格 |

一句话：**批准 ≠ 验收通过**；批过仍可能评价失败；评价通过也不等于曾被人批过。

---

## 3. 架构（本仓库）

| 层 | 位置 | 说明 |
|----|------|------|
| 策略 | `app/hitl/policy.py` | 读放行；写/shell 要批；黑名单硬拒；`mcp_call*` 按内层名/参数启发 |
| 提案 | `diff_preview.py` | 本地 diff/命令；MCP → `mcp_target` / `mcp_args_preview` |
| 闸门 | `gate.py` | load 时包装；跳过只读；批准后写/shell→`apply_*`，MCP→`inner.invoke` |
| 载入 | `tools/loader.py` → `load_agent_tools` | HITL 开则 `wrap_tools_with_hitl` |
| 连拒 | `reject_recovery.py` + tools 出口 | `hitl_reject_count`；达阈值标 failed |
| SSE | `manus.py` / `/stream` | `hitl_required` 扁平字段含 MCP 预览 |

```text
load_agent_tools → wrap（写/shell/mcp*）
reason → tools →（HITL interrupt?）→ 评价/推进
         └ 连拒≥阈值 → failed → replan（或 abandoned）
```

---

## 4. 关键开关（`.env`）

| 变量 | 默认 | 作用 |
|------|------|------|
| `HITL_ENABLED` | `true` | 总开关；false 全放行 |
| `HITL_REJECT_REPLAN` | `true` | 连拒达阈值是否升格 replan |
| `HITL_REJECT_REPLAN_THRESHOLD` | `3` | 连续人拒次数 |
| `PLAN_MAX_REPLANS` | `2` | replan 上限（用尽则 abandoned） |

---

## 5. 如何自测

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_hitl_dyn_*.py tests/test_ca6_hitl_*.py -q
.\.venv\Scripts\python.exe -m evals.ca7.run_ca7 --hard100-only   # 含 HITL-DYN 扩展，当前 123 题
```

真模型：`/stream` 写文件 → `hitl_required` → approve（见 [`../records/2026-11-30-HITL-DYN-D5.md`](../records/2026-11-30-HITL-DYN-D5.md)）。

---

## 6. 切片对照

| 步 | 结果 |
|----|------|
| D0 | 规则拍板（MCP 默认要批；D4 必做） |
| D1 | policy + schema 启发 |
| D2 | 包装面扩到 mcp/未知 |
| D3 | MCP 提案 + SSE |
| D4 | 连拒→replan / 用尽停 |
| D5 | 单测 + hard + live |
| D6 | 本文档与归档 |

---

## 7. 明确未做 / 后备

- **PRIV-FILTER**：只读路径泄密 / 输出脱敏 / 外发闸（与 HITL 许可分开）  
- MCP 网关侧完整鉴权与并行 `mcp_call_many`（**MCP-PAR**）  
- 前端独立审批产品化（仍用 `/stream`）
