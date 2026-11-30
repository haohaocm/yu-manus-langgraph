# HITL-DYN：学习提纲

> **已完成落地：** [`HITL-DYN-本仓库落地.md`](HITL-DYN-本仓库落地.md)（D0～D6，2026-11-30）  
> 对照：[`验证环-本仓库落地.md`](验证环-本仓库落地.md)（正确性）≠ HITL（许可）。

本文保留作「动手前概念」；实现细节以落地总览为准。

---

## 1. CA-6 基线 → DYN 补上的缺口

| 块 | 文件 | CA-6 | HITL-DYN 后 |
|----|------|------|-------------|
| 策略 | `policy.py` | 写/shell；MCP 一刀切要批 | 内层名/参数启发；只读 MCP 可 allow |
| 提案 | `diff_preview.py` | 本地 diff/命令 | + `mcp_target` / 参数摘要 |
| 闸门 | `gate.py` | 主要包写/跑 | 包 mcp* / 未知；只读跳过 |
| 连拒 | `reject_recovery.py` | 仅回 reason | 计数→replan / 用尽停 |
| 前端 | `/stream` | 批写文件 | 展示 MCP 字段 |

---

## 2. 要先懂的知识

| # | 概念 | 为什么 |
|---|------|--------|
| 1 | **HITL ≠ 验证环** | 许可（能不能做）vs 结果对不对 |
| 2 | **LangGraph `interrupt` / `Command(resume=)`** | 闸门怎么停、怎么续（对照 `gate.py`） |
| 3 | **策略纯函数 vs 闸门** | 分级可单测；不要和 UI 缠在一起 |
| 4 | **MCP tool schema** | `name` / `description` / 参数里是否像 path、command、URL、delete |
| 5 | **包装点** | `load_agent_tools` / `wrap_tool_with_hitl`：动态工具也要进闸 |
| 6 | **拒绝恢复** | 现已是 ToolMessage 失败回 reason；可选：累计拒绝 → replan（与 VERIFY 的 failed→replan 类似但触发源不同） |

建议阅读顺序：

1. `app/hitl/policy.py`（全文注释）  
2. `app/hitl/gate.py`  
3. `doc/records/2026-11-26-CA-6-HITL-S1至S4.md`  
4. `app/tools/mcp_dynamic.py`（动态工具怎么注册）  
5. `app/graph` 里 HITL resume / stream 相关  

---

## 3. 建议实现切片（与计划一致）

| 步 | 内容 |
|----|------|
| D0 | 冻结：MCP/动态工具风险规则表；拒绝是否接 replan |
| D1 | `classify` 扩展：按工具名 + schema 启发式 → allow / need_approve / hard_deny |
| D2 | 包装名单：所有 `mcp_*` 与动态注册工具走 `wrap_tool_with_hitl` |
| D3 | 提案字段：MCP 参数摘要进 SSE（路径/命令类高亮） |
| D4 | ✅ 连拒 ≥3 → replan；用尽 abandoned |
| D5 | ✅ 单测 + hard + live `/stream` |
| D6 | ✅ 落地文档与归档 |

---

## 4. 和大厂的关系

- Cursor 类：写/终端强确认；扩展工具按声明风险或默认谨慎。  
- 拒绝后继续对话、不杀会话——你们已具备。  
- 「动态工具细分级 + 拒绝后重规划」是增强，不是从零造 HITL。

## 5. 和「只读泄密」不是同一层（后续可选）

HITL 管 **副作用许可**（写盘/shell/远程变更前问人）。  

另一种风险：工具全是 **read / list**，但内容含身份证号、密钥，模型再经聊天/MCP **外传**——这是 **数据流出 / 隐私**，不是「要不要批准写文件」。

常见防御（大厂分层，不必一次做完）：

| 层 | 做法 |
|----|------|
| 路径/语料白名单 | 禁止读 `~/.ssh`、`.env`、通讯录类目录 |
| 输出脱敏 | ToolMessage / 总结前扫密钥、手机号等再回喂 |
| 外发闸 | 对「发网络/MCP 上传」单独 need_approve 或 hard_deny |
| 审计 | 记录读了哪些敏感路径 |

→ 可后备：**PRIV-FILTER** / 与 **CRED-SCORE** 邻近；**不阻塞 HITL-DYN**。

落地总览：[`HITL-DYN-本仓库落地.md`](HITL-DYN-本仓库落地.md)  
开发计划：[`../development/plans/2026-11-30-HITL-DYN-动态风险与拒绝恢复.md`](../development/plans/2026-11-30-HITL-DYN-动态风险与拒绝恢复.md)
