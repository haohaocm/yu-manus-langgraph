# 对照大厂编码 Agent：现状 vs 差距

**版本锚点：** 本仓 **1.12.14 + EVAL-ENG**（2026-12-18；上版 1.12.10 / 12-13）  
**对照对象：** Cursor、Devin、Claude Code / Codex 类「能写真实工程」的编码 Agent（产品观感，非逐 API 对标）

---

## 1. 一句话

本仓已具备 **写项目主环的 MVP**（工作区、检索、改文件、shell、计划、HITL、对话壳/IDE 雏形、切块与进模硬帽），12-13 之后又补上了 **长期记忆、按任务类型的 reason、可读范围扩大、Java 网关集成、工程任务回归集**。  
**EVAL-ENG 第一份真模型基线把差距量化了：** 12 道小工程题，题级通过只有约 2～3 成。主要挂在 **工具调用格式与参数转义**（tool call 漏成正文、`\n`/三引号写坏代码、整文件覆盖丢内容），而不是「不会想」。这是当前离大厂最近、也最该先补的一块。

---

## 2. 对照表

| 能力面 | 大厂常见水准 | 本仓（12-18） | 差距与待开发 |
|--------|--------------|---------------|--------------|
| **工作区** | 打开 folder = 工程根；多根/远程 | `WORKSPACE_ROOT` 沙箱；**FS-SCOPE：读可出根（敏感黑名单），写仍锁根** | 多根、远程 SSH 工作区 |
| **检索** | 符号/AST + 向量库 + 增量；秒级 | hybrid + IDX-INC + AST/ROUTE + 可选 PG+pgvector | 默认切 PG（VEC-DB-DEFAULT）；多语言符号 |
| **编辑** | 多文件补丁、差异审阅、格式化 | `write_file` / `str_replace` + HITL 预览 + **`.py` 写前语法检查、覆盖删定义拒写**（TOOLCALL-ROBUST） | 转义写坏、覆盖丢内容已清零；仍缺「没读就改」拦截、LSP/诊断闭环 |
| **工具调用稳定性** | 模型原生 function calling 稳定 | Qwen2.5-32B-AWQ + vLLM hermes + **漏出 `<tool_call>` 宽容解析与回喂重试** | 漏成正文 6→0；EVAL-ENG 6/12→8/12。剩余失败是改不完整、失败后直接收尾（VERIFY-GATE） |
| **终端** | 真 PTY、多会话、后台任务 | 受控 `run_shell` + 一键 HTTP shell | 真 PTY、长任务流 |
| **计划 / 执行** | 任务分解、并行子任务、检查点 | Plan + CLF + **REASON-TASK（按任务类型定制 policy/工具白名单）** + VERIFY | 「改完必须跑测试再收尾」的硬门禁（plan_verify_task 默认关） |
| **上下文** | 强压缩、规则/摘要、按引用回查 | 近窗投影 + TOK-1 硬帽 + **SUMMARIZE 只看本轮** | 按符号引用；用量可观测 |
| **UI** | 成熟 IDE 嵌入 / Web 产品 | 对话壳 + 轻 IDE（树/Monaco，**类型图标、运行中可打草稿**） | 消息队列（FE-QUEUE）、Git/终端面板、桌面包 |
| **记忆** | 用户/项目长期记忆、规则库 | **LONG-MEM：agent.md 规则 + preferences.md 偏好 + 分层/剪枝/过期报告 + AGENTS.md/CLAUDE.md 只读合并** | 聊天档案检索（LONG-MEM-CHAT） |
| **安全** | 沙箱、密钥扫描、权限模型 | 路径沙箱 + HITL + **敏感读 hard_deny** | 内容级脱敏（PRIV-FILTER，后置） |
| **评测** | 内部评测集 + 线上质量门禁 | 算法 judge + **EVAL-ENG：12 题工程回归集、隐藏测试判分、pass@k、自动对比上一份** | 接 CI 当门禁；扩题（多语言、更大仓） |
| **集成** | IDE/云/团队/计费 | **INT-1：Java 网关转发 run/SSE** + 实验室模型 | 部署与多租户、限流（INGRESS-LIMIT） |

---

## 3. 建议开发优先级（与待办对齐）

| 优先级 | 做什么 | 为何 |
|--------|--------|------|
| ✅ | 工具调用稳定性（TOOLCALL-ROBUST，12-18 收口：6/12→8/12） | 基线最大失败来源已清零 |
| **近** | 收尾前强制自检（VERIFY-GATE） | 剩余失败：没读就改、全没命中就收尾、只读不改就收尾 |
| **中** | 上下文预算（CTX-8K） | Agent 步数变多后会撞 vLLM 8192 上限 |
| **中** | VEC-DB-DEFAULT、真 PTY、FE-QUEUE | 日常写项目体感 |
| **中后** | LONG-MEM-CHAT、CRED-LLM、INGRESS-LIMIT | 产品化与稳健 |
| **后置** | PRIV-FILTER、FE-DESKTOP、换模型供应商抽象 | 安全与集成，不挡「写得动」 |

---

## 4. 本仓相对「从零」的优势

- 图编排、HITL、增量索引、结构切块、进模硬帽、长期记忆、对话壳+轻 IDE **已串通**
- **有了可重复的工程回归集**：改 prompt/图/工具后能用同一把尺子量变好还是变坏
- 有 ensure/stop_env、dogfood 记录、按切片开发的习惯，适合继续学生节奏演进

---

## 5. 相关文档

- 待办瘦表：[`../development/待办清单.md`](../development/待办清单.md)
- EVAL-ENG 知识页：[`EVAL-ENG-工程任务回归集.md`](EVAL-ENG-工程任务回归集.md) · 基线：[`../records/2026-12-18-EVAL-ENG-基线.md`](../records/2026-12-18-EVAL-ENG-基线.md)
- 完成情况：[`../development/平台完成情况-v1.12.14.md`](../development/平台完成情况-v1.12.14.md)
