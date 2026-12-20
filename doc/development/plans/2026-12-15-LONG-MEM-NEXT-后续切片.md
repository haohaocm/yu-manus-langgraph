# LONG-MEM-NEXT：长期记忆后续切片边界

> **状态：** 📝 计划落盘（**本文件 = NEXT-P0，只规划不编码**）  
> **日期：** 2026-12-15  
> **前置：** LONG-MEM P0（V0～V4）已收口 → [`2026-12-14-LONG-MEM-P0-跨会话长期记忆.md`](2026-12-14-LONG-MEM-P0-跨会话长期记忆.md)  
> **知识：** [`../../knowledge/LONG-MEM-跨会话记忆.md`](../../knowledge/LONG-MEM-跨会话记忆.md)

---

## 1. 背景与目标

### 要解决什么

P0 已具备：

- 规则 → 工作根 `agent.md`（Human / Auto）；开跑 **ingress 快路径** + 可早退  
- 偏好 → `preferences.md`；**结束** `persist_run` 抽取  
- `LongMemory` cache + 进 reason 截断块  

用户真实使用中仍缺的增强（待办已列代号），本计划把它们 **切成可点名的刀**，并钉死边界，避免：

- 破坏现有 `agent.md` 分区与双文件体系  
- 启动时全树灌记忆撑爆 token  
- 与代码 **VEC-DB / hybrid** 混桶  

### 非目标（整份 NEXT 都不做）

- 重写 P0 真源（仍以 Markdown 文件为准，不默认改成向量库）  
- 用 `README.md` 当记忆真源  
- 把偏好写进 `agent.md`  
- 把聊天档案检索塞进代码索引（`manus_vec`）  
- 一次实现全部 LONG-MEM-*（必须按刀点名）

---

## 2. 现状（编码时对照）

| 已有 | 位置 / 行为 | NEXT 关系 |
|------|-------------|-----------|
| `LongMemory` | `app/context/long_mem/store.py` | 后续刀优先往此类集中，避免散落 |
| 开跑规则快路径 | `maybe_remember_rules` + ingress | **MID** 要补「中途」触发，勿拆掉开跑路径 |
| 结束偏好 | `persist_run` + prefs 开关 | HITL/PRUNE 可挂前后钩，默认行为兼容 |
| 进模帽 | `LONG_MEM_PROMPT_MAX_CHARS` | NEST 加载后仍必须服从截断 |
| 工作根沙箱 | `WORKSPACE_ROOT` | 子目录 `agent.md` 不得逃出沙箱 |

---

## 3. 切片表（每刀：做什么 / 工作目标 / 如何测试）

推荐实现顺序见 §7。**编码须用户点名刀号**，本 P0 只定边界。

### 刀 A — LONG-MEM-MID（高）

> **细计划：** [`2026-12-15-LONG-MEM-MID-中途记规则.md`](2026-12-15-LONG-MEM-MID-中途记规则.md) — ✅ M0～M1；M2 补漏按用户判断不做

| 项 | 内容 |
|----|------|
| **做什么** | 对话**中途**（非仅开跑）说「请记住…」也能抽规则写入 `agent.md` ## Auto |
| **工作目标** | **能力**：用户跑到一半才补规则，不必新开一轮专记。<br>**关键概念**：开跑快路径 = ingress；中途 = 图内（如 reason/tools 旁或专用检查）再触发同一套「匹配→LLM 抽→写入」。<br>**输入/输出**：复用 `match_remember_rules_intent` / `extract_rules_with_llm` / `append_auto_rules`；中途写入后本轮继续，**默认不早退**（与「仅记规则」开跑早退区分）。<br>**边界**：不重复写同一条文（可与 PRUNE 轻量去重联立，或本刀做简单规范化比对）；不改偏好时机。<br>**关系**：依赖现有 `LongMemory`；为 HITL 预留「写入前可拦」挂点。 |
| **如何测试** | 单测：模拟状态「已过 ingress、用户新消息含记住」→ Auto 区增加条文；真模型：先普通任务再中途「记住：提交信息用中文」→ 文件有条且任务可继续 |

### 刀 B — LONG-MEM-NEST（中）

> **细计划：** [`2026-12-15-LONG-MEM-NEST-子目录agent.md.md`](2026-12-15-LONG-MEM-NEST-子目录agent.md.md) — ✅ N0～N2 完成

| 项 | 内容 |
|----|------|
| **做什么** | 支持子目录 `agent.md`：**仅当 Agent 工作上下文进入该目录时再加载**，不全树启动灌入 |
| **工作目标** | **能力**：大仓按模块放局部规则，不抢全局 token。<br>**关键概念**：根 `agent.md` = 全局；子路径 `agent.md` = 作用域规则；合并进 reason 块时标明路径。<br>**输入/输出**：根据当前 cwd / 最近读写 path / 用户点名目录解析「生效集合」；`refresh` 可增量。<br>**边界**：**禁止**启动递归扫全树；子文件仍须在 `WORKSPACE_ROOT` 内；Human/Auto 分区语义与根文件一致。<br>**关系**：在 MID 之后或并行前先定「作用域解析」API，避免两处各写一套。 |
| **如何测试** | 单测：根+`pkg/agent.md`，cwd 在 pkg 外只见根；进入 pkg 后块内出现子规则；路径出逃拒绝 |

### 刀 C — LONG-MEM-HITL（中）

| 项 | 内容 |
|----|------|
| **做什么** | 自动写入规则（及可选偏好）前：**预览条文 + 人批/拒绝**（可配置开关，默认关以兼容今日行为） |
| **工作目标** | **能力**：敏感仓可防 Agent 乱写约定。<br>**关键概念**：复用现有 HITL 通道（interrupt / `hitl_required`），记忆写入视为一类需批动作。<br>**输入/输出**：待写条文列表 → 人批 → 写入或丢弃；拒绝不污染 Auto。<br>**边界**：默认 `LONG_MEM_WRITE_HITL=false` 与 P0 行为一致；不做完整权限系统。<br>**关系**：挂在 MID/开跑写入点之前；与 CA-6 策略对齐文案。 |
| **如何测试** | 开开关：触发记住 → SSE/`waiting_hitl` → approve 后文件有条；reject 后无新条 |

### 刀 D — LONG-MEM-PRUNE（中后）

| 项 | 内容 |
|----|------|
| **做什么** | Auto / 偏好：**去重、过期或冲突审计**（可先做去重+简单冲突报告） |
| **工作目标** | **能力**：长期使用后 `agent.md` 不至于无限变长、互相打架。<br>**关键概念**：去重 = 规范化字符串/嵌入可选（本刀优先字面与轻量规范化）；冲突 = 标记待人处理，不擅自删 Human 区。<br>**输入/输出**：`prune_auto_rules()` / 审计报告；可选定时或写入后触发。<br>**边界**：**永不自动改 Human 区**；不做向量聚类（交给 VEC 后置）。<br>**关系**：MID 写入后可调用轻量去重。 |
| **如何测试** | 单测：重复追加同一规则 → Auto 仍一条；冲突两条保留并出报告 |

### 刀 E — LONG-MEM-AGENTS-ALIAS（低）

| 项 | 内容 |
|----|------|
| **做什么** | 只读兼容 `AGENTS.md` / `CLAUDE.md`：与根 `agent.md` **合并进模**；真源仍推荐 `agent.md` |
| **工作目标** | **能力**：打开外来仓也能吃到社区约定文件。<br>**边界**：默认不反向写入这些别名文件；冲突时 `agent.md` Human > Auto > 别名只读。<br>**关系**：可与 NEST 独立；实现量小可插队。 |
| **如何测试** | 仅有 `AGENTS.md` 时 reason 块可见；与 `agent.md` 并存时不重复灌爆帽 |

### 刀 F — LONG-MEM-CHAT（中后 · 另册）

| 项 | 内容 |
|----|------|
| **做什么** | **另开专题计划**：聊天档案格式 + `search_chat` 工具；与规则/偏好分桶 |
| **工作目标** | **能力**：按话题找回「上次怎么说的」，不是项目约定。<br>**边界**：本 NEXT 文件**不展开实现步骤**；点名后再写独立 plan。<br>**关系**：勿与 VEC-DB 代码索引混桶。 |
| **如何测试** | （另册验收） |

### 刀 G — LONG-MEM-VEC（后置）

| 项 | 内容 |
|----|------|
| **做什么** | 记忆条数很大后再对 **规则/偏好/聊天档案** 做向量检索 |
| **工作目标** | **能力**：超长记忆可语义召回。<br>**边界**：独立 collection / 路径；**禁止**写入代码 `manus_vec` 业务索引。<br>**关系**：CHAT 与 PRUNE 稳定后再做。 |
| **如何测试** | （后置）召回 top-k 与字面文件一致可解释 |

---

## 4. 涉及文件（实现时预计，本 P0 不改代码）

| 路径 | 可能改动的刀 |
|------|----------------|
| `app/context/long_mem/store.py`（`LongMemory`） | MID / NEST / PRUNE / ALIAS |
| `app/runtime/ingress.py` / 图节点 | MID 挂点；HITL 闸 |
| `app/runtime/persist_run.py` | HITL 偏好；PRUNE |
| `app/config.py` / `.env.example` | 新开关 |
| `doc/knowledge/LONG-MEM-跨会话记忆.md` | 每刀收口补一节 |
| `tests/test_long_mem_*.py` | 各刀单测 |

---

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| MID 与开跑双触发重复写 | 写入前规范化去重；或「本 run 已写标记」 |
| NEST 误扫全树 | API 禁止 list-all；只按当前作用域 path 读 |
| HITL 默认开启打断现有 dogfood | **默认关** |
| PRUNE 误删人写规则 | 只动 Auto；Human 只读 |
| VEC 混桶 | 文档+代码路径双禁 |

回滚：各刀独立 env 开关；关开关即回 P0 行为。

---

## 6. 验收清单（NEXT 整包「计划」本身）

- [x] 本文件落盘，七刀边界与测试口径写清  
- [x] 明确 **不破坏** 现有 `agent.md` / `preferences.md` 双真源  
- [x] 待办：NEXT-P0 计划完成；各 LONG-MEM-* 仍待点名编码  
- [ ] （编码阶段）每刀单独点名、单独验收后归档  

---

## 7. 建议点名顺序

1. **LONG-MEM-MID** — 体感缺口最大  
2. **LONG-MEM-HITL**（若要安全闸）或 **LONG-MEM-NEST**（若大仓分模块）  
3. **LONG-MEM-PRUNE**  
4. **LONG-MEM-AGENTS-ALIAS**（可随时插）  
5. **LONG-MEM-CHAT** 另册 → 再 **LONG-MEM-VEC**  

穿插：前端 **自测-LONG-MEM-FE** 可验证 P0，不阻塞 MID 计划。

---

## 8. 等待确认

请确认本边界后，再点名第一刀编码（例如：「做 LONG-MEM-MID」）。  
**请确认后我再开始编码。**
