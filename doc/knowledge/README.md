# knowledge（知识文档）

存放「理解类」文档：系统组成、框架原理、业界做法对照等。

| 文档 | 说明 |
|------|------|
| [FE-CHAT-B-IDE壳.md](FE-CHAT-B-IDE壳.md) | 对话旁文件树 / Monaco / 命令输出 |
| [EVAL-HOT100-JUDGE.md](EVAL-HOT100-JUDGE.md) | 算法真判题 + Hot100 扩题（非 print OK） |
| [对话壳前端使用与启动.md](对话壳前端使用与启动.md) | **主入口 `/` 对话壳**：启动、用法、HITL/Stop、静态目录 |
| [FE-CHAT-A-对话壳.md](FE-CHAT-A-对话壳.md) | 对话壳能力与 DSH 布局 |
| [HITL-工作根shell信任.md](HITL-工作根shell信任.md) | 工作根内 shell 免批策略 |
| [用本Agent开发真实项目.md](用本Agent开发真实项目.md) | 指 WORKSPACE_ROOT 写真工程 |
| [项目组成与LangGraph实现.md](项目组成与LangGraph实现.md) | 本仓库边界、目录、运行时拓扑（Qwen + **bge**）、LangGraph 对应 Java |
| [Cursor与DeepSeek-Harness上下文工程.md](Cursor与DeepSeek-Harness上下文工程.md) | Cursor / DeepSeek Harness 上下文工程详解与对本项目的启示 |
| [完备投影-本仓库落地.md](完备投影-本仓库落地.md) | 近窗+摘要+pointers 在本仓库的模块与配置 |
| [MEM-LAYERS-三类记忆.md](MEM-LAYERS-三类记忆.md) | 短期 / 会话 / 运行日志：契约 + 管理类 API（F0） |
| [LONG-MEM-跨会话记忆.md](LONG-MEM-跨会话记忆.md) | 跨 thread 长期记忆 V0～V4 收口 |
| [CRED-SCORE-本仓库落地.md](CRED-SCORE-本仓库落地.md) | 证据可信度：打谁/时机/与 HITL·VERIFY·surface 边界（C0） |
| [ERR-1-工具失败回喂.md](ERR-1-工具失败回喂.md) | 工具契约失败结构化回喂（≠ VERIFY / 瞬时重试） |
| [工具路径感知并行.md](工具路径感知并行.md) | 工具批调度三层：提示 / 路径切批 / per-path 锁 |
| [reason节点执行流程.md](reason节点执行流程.md) | reason 流程图 + next_prompt 拼块说明 |
| [CRED-SCORE-学习提纲.md](CRED-SCORE-学习提纲.md) | LEARN-CRED 口述与过关摘要 |
| [验证环-本仓库落地.md](验证环-本仓库落地.md) | 业务合格 vs 工具成功 |
| [HITL-DYN-本仓库落地.md](HITL-DYN-本仓库落地.md) | 动态/MCP 许可闸 |
| [PLAN-CLF-本仓库落地.md](PLAN-CLF-本仓库落地.md) | 简单/复杂 hybrid 分流 |
| [REASON-TASK-按任务类型定制reason.md](REASON-TASK-按任务类型定制reason.md) | 任务类型 → policy + 工具白名单 |
| [QUERY-REWRITE-本仓库落地.md](QUERY-REWRITE-本仓库落地.md) | 入口提问整理 |
| [CHUNK-AST-结构切块.md](CHUNK-AST-结构切块.md) | Python 按函数/类切块（vs 行窗） |
| [CHUNK-ROUTE-切块分流.md](CHUNK-ROUTE-切块分流.md) | 按后缀分流切块（line/ast/auto；md 标题） |
| [对照大厂编码Agent-差距.md](对照大厂编码Agent-差距.md) | vs Cursor/Devin：差距与待开发 |
| [TOK-1-进模token硬上限.md](TOK-1-进模token硬上限.md) | 进模总预算裁剪（投影之后） |
| [VEC-DB-PostgreSQL-pgvector.md](VEC-DB-PostgreSQL-pgvector.md) | 外置向量：PG+pgvector 选型（V0✅） |
| [SUBAGENT-EXP-本仓库落地.md](SUBAGENT-EXP-本仓库落地.md) | Explore 只读探索小 Agent |
| [INGRESS-PRE-本仓库落地.md](INGRESS-PRE-本仓库落地.md) | 图外开跑管道（门卫） |
| [LangGraph学习笔记.md](LangGraph学习笔记.md) | LEARN-LG |
| [Plan结构-大厂对照与本仓库.md](Plan结构-大厂对照与本仓库.md) | Plan 对照 |
| [Agent结束策略-判定思路对照.md](Agent结束策略-判定思路对照.md) | 结束三种出口对照 |

新增知识类文章请放本目录，并在本表补一行。
