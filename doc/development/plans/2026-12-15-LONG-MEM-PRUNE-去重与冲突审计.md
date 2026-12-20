# LONG-MEM-PRUNE：去重加厚与冲突审计

> **状态：** ✅ **P0～P1 + P2a + P2b 已收口**  
> **P2b：** 过期/误桶只进报告，见 [`2026-12-17-LONG-MEM-PRUNE-P2b-过期标记与误桶告警.md`](2026-12-17-LONG-MEM-PRUNE-P2b-过期标记与误桶告警.md)  
> **P0：** 字面去重 + `LongMemory.prune`  
> **P1：** `detect_line_conflicts`（不调 LLM）  
> **P2a：** `LONG_MEM_PRUNE_ON_WRITE`（默认 true）写入后只压重复  

> **日期：** 2026-12-15  
> **总册：** [`2026-12-15-LONG-MEM-NEXT-后续切片.md`](2026-12-15-LONG-MEM-NEXT-后续切片.md) 刀 D  
> **依赖：** LONG-MEM P0 + MID-M1（写入时 Auto 正文去重已有）  
> **关联决策：** LONG-MEM-HITL **不做**（见 [`淘汰与延后方案.md`](../淘汰与延后方案.md)）  
> **用户已对齐策略：** 去重可自动；冲突只报告、不擅自删；**永不自动改 Human**

---

## 1. 背景与目标

### 要解决什么

长期使用后：

1. **`agent.md` Auto / `preferences.md` 越写越长**（重复条目、历史堆积）。  
2. **条文相互冲突**（如「必须跑测试」vs「禁止跑测试」），进模时干扰 Agent。

### 目标（白话）

- **去重：** 字面/轻量规范化相同的条目只留一条；写入路径与事后扫库共用同一套键。  
- **冲突：** 启发式找出可疑对立对 → **审计报告**；默认**不自动删除**任一条。  
- **分区：** 只动/只标 **Auto** 与 **preferences**；**Human 只读**。

### 非目标

- 写入前 HITL 批准（已淘汰）  
- 向量语义聚类 / embedding 去重（交给 LONG-MEM-VEC）  
- 自动改 Human、自动「裁决」冲突后静默删条  
- 聊天档案（LONG-MEM-CHAT）清理  
- 子目录 `agent.md` 的 PRUNE（本刀只做**工作根**；NEST 子文件后置）

---

## 2. 现状

| 能力 | 现状 | 缺口 |
|------|------|------|
| Auto **写入时**去重 | `LongMemory.append_auto_rules` + `_rule_body_dedupe_key`（去日期前缀/大小写） | 历史文件里若已有重复行，**不会**自动清 |
| 偏好写入去重 | `append_preferences` 自有一套 lower/去日期逻辑 | 与 Auto **未共用**同一规范化函数；事后不清扫 |
| 冲突检测 | 无 | 对立条文会同时进模 |
| 审计报告 | 无 | 自测/运维看不到「删了啥、疑似冲突」 |
| 过期 | 仅 bullet 带 `[日期]`，无策略 | 可选后置 |
| 分桶脏数据 | 自测曾出现规则条文进 `preferences.md` | 可标「疑似误桶」，本刀可不自动搬迁 |

相关代码：`app/context/long_mem/store.py`（`append_*`、`_rule_body_dedupe_key`）。

---

## 3. 策略摘要（实现口径）

| 问题 | 策略 | 自动写盘？ |
|------|------|------------|
| 太长 / 重复 | 统一 `normalize_mem_line_key`；`prune_*` 扫文件压重复 | **是**（仅删重复行，保留首次出现） |
| 打架 | 启发式对立对 → `PruneAuditReport.conflicts` | **否**（只报告） |
| Human | 解析时跳过；报告可列出 Human 行数但不修改 | 禁止写 |
| 进模膨胀 | 沿用现有 `format_*` 字符帽（本刀不改帽算法） | — |

**触发（本刀默认）：**

1. **显式 API / 函数**：`prune_workspace_long_mem(workspace)`（单测与手工主入口）。  
2. **可选开关**（P1 末或 P2）：写入 Auto/偏好成功后调用「仅去重、不做冲突」的轻量 prune（默认关，避免每次写盘都重写文件）。

---

## 4. 步骤表

### P0 — 统一去重键 + 事后压重复 + 报告骨架

| 项 | 内容 |
|----|------|
| **做什么** | 抽出共用规范化键；实现 `prune_auto_rules` / `prune_preferences`；重复行只留第一条；返回结构化报告 |
| **工作目标** | **能力：** 对已膨胀的 Auto/偏好跑一次即可压掉字面重复；`append_*` 与 prune 用同一套键，避免「写入认为不重复、扫库又认为重复」。<br>**关键概念：** prune（清理）= 事后整理文件；dedupe key（去重键）= 比较用的规范化正文，不是展示给用户的原文。<br>**输入/输出：**<br>• 入：`workspace`（默认工作根）、可选 `dry_run=True`（只报告不写盘）<br>• 出：`PruneAuditReport`：`auto_removed` / `prefs_removed` 列表、`auto_kept`/`prefs_kept` 计数、`dry_run`、`conflicts=[]`（P0 空）<br>• 写盘：重写 Auto 区或 preferences 正文；**Human/preamble/other 原样保留**<br>**边界：** 不做冲突启发式；不删「近似但不完全相同」的行；不碰子目录 `agent.md`。<br>**关系：** 给 P1 报告结构打底；可复用/替换 `store` 内私有 `_rule_body_dedupe_key`。 |
| **如何测试** | 单测 tmp 工作根：Auto 区两行相同正文不同日期 → prune 后剩 1 行；`dry_run=True` 文件不变且报告 `auto_removed` 有条目；Human 区故意放重复 → 文件 Human 不变；偏好文件同样测一条。命令：`pytest tests/test_long_mem_prune.py -q` |

### P1 — 冲突审计（只报告）

| 项 | 内容 |
|----|------|
| **做什么** | 对 Auto（+ 可选 preferences）做轻量对立检测，填入 `report.conflicts` |
| **工作目标** | **能力：** 人一眼看到「可能打架」的条文对，自行改 `agent.md`；Agent 不擅自删。<br>**关键概念：** 冲突审计 ≠ 自动仲裁；MVP 用规则/关键词，不用 LLM（省成本、可单测）。<br>**输入/输出：**<br>• 每条 conflict：`a`、`b`（原文或截断）、`reason`（如 `oppose_must_forbid`）<br>• 启发式 MVP（可配置表）：同一主题词（测试/pytest、网络、删文件等）上同时出现「必须/应当/总是」与「禁止/不要/切勿」类对立<br>• **不写盘**（除非同次调用里 P0 去重写盘与审计一起跑）<br>**边界：** 召回宁可漏不可乱报删；误报可接受为「待人看」；不做语义 embedding。<br>**关系：** 依赖 P0 报告类型；与 HITL 无关。 |
| **如何测试** | 单测：Auto 含「提交前必须跑 pytest」+「禁止跑任何测试」→ `conflicts` 长度 ≥ 1；仅一条正向规则 → `conflicts` 空。`pytest tests/test_long_mem_prune.py -q -k conflict` |

### P2 — 可选加厚（点名再做；计划里先钉口径）

| 项 | 内容 |
|----|------|
| **做什么** | （A）写入成功后可选轻量 prune（仅去重）；或（B）过期标记；或（C）「规则误入 preferences」告警 |
| **工作目标** | **能力：** 少手工跑全量 prune；脏分桶可发现。<br>**边界：** 默认开关关闭；过期**默认只标记/报告不删**；误桶**默认不自动搬到 agent.md**。<br>**关系：** 不阻塞 P0/P1 验收。 |
| **如何测试** | 各子项单独单测；未点名则本步可整段跳过 |

---

## 5. 涉及文件（预计）

| 路径 | 用途 |
|------|------|
| `app/context/long_mem/prune.py`（新） | 规范化键、冲突启发式、`prune_workspace_long_mem`、`PruneAuditReport` |
| `app/context/long_mem/store.py` | `append_*` 改用共用 key；可选暴露 `LongMemory.prune(...)` 门面 |
| `app/context/long_mem/__init__.py` | 导出 |
| `app/config.py` / `.env.example` | 可选：`LONG_MEM_PRUNE_ON_WRITE`（默认 false，属 P2） |
| `tests/test_long_mem_prune.py`（新） | P0/P1 单测 |
| `doc/knowledge/LONG-MEM-跨会话记忆.md` | 补 PRUNE 一小节 |
| `doc/development/待办清单.md` / `已完成归档.md` | 收口时更新 |

**本刀默认不改图节点**；不以 Agent 工具形式暴露（若需要 `prune_long_mem` 工具另开点名）。

---

## 6. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 误把近似不同规则当成重复 | 仅规范化后**完全相同**才删；不靠 embedding |
| 冲突启发式误报 | 只进报告；文案标明「可疑」 |
| 重写文件丢分区 | 复用现有 `parse_agent_md_sections` / `render_agent_md` |
| 与 M1 行为漂移 | 共用同一 `normalize_mem_line_key` |
| dry_run 与写盘搞混 | 报告字段 `dry_run` + 单测双路径 |

回滚：删除/关闭 `prune` 调用即可；写入路径可保留共用 key（低风险）。

---

## 7. 验收清单

- [x] P0：历史重复 Auto/偏好可被压成一条；Human 不变；`dry_run` 不写盘  
- [x] P0：`append_auto_rules` 与 prune 使用同一去重键（`normalize_mem_line_key`）  
- [x] P1：构造对立对能出 `conflicts`；无对立则空  
- [x] 知识文有 PRUNE 口径；待办/归档更新（P0～P1）  
- [x] P2a：写后轻量 prune（`LONG_MEM_PRUNE_ON_WRITE`）  
- [x] P2b：过期/误桶报告（不删、不搬迁）  

---

## 8. 建议执行顺序

1. **先做 P0**（去重加厚 + 报告）— 立刻缓解「preferences 里重复/历史重复」  
2. **再做 P1**（冲突报告）  
3. P2 按需点名  

---

## 9. 等待确认

请确认后我再开始编码。  
若同意，请直接点名例如：**「同意，先做 P0」** 或 **「同意，做完 P0～P1」**。
