# LEARN-CODELOOP（2026-12-13）

**状态：** ✅ 口述完成（不改代码）  
**目的：** 断档后接上「写项目闭环」概念，对照 Cursor / Devin，映射本仓现有能力。

## 写 → 测 → 改（大厂编码 Agent 共性）

1. **写**：在工作区改文件（多文件、路径明确），不是只聊天给代码片段。  
2. **测**：用终端/测试跑验证；失败信息回到 Agent 上下文。  
3. **改**：根据失败再改文件，循环直到绿或人工介入。  
4. **人在环（HITL）**：危险操作（出逃路径、黑名单、未信任能力）停下来等人批。

## 本仓映射（各管哪一段）

| 环节 | 本仓落点 | 说明 |
|------|----------|------|
| 发任务 | 对话壳 `/`（FE-CHAT-A） | Composer 发消息 → SSE → `/agent/run` 或 stream |
| 看文件 | IDE 壳（FE-CHAT-B） | 文件树 / Monaco / `/workspace/*` 读工作区 |
| 写盘 | `write_file` + HITL 写信任 | 工作根内可免批；出逃要批 |
| 跑命令 | `run_shell` + HITL shell 信任 | 根内 cwd 可免批；黑名单硬拒 |
| 命令可见 | IDE「命令输出」面板 | 看 Agent 跑过什么，不等同真 PTY |
| 算法验收 | `judge_file`（catalog 对照） | **不以** Agent `print('OK')` / 自写 assert 为准 |
| 终止 | `terminate` | outcome/reason；狗食看 `completed` + 无多余 HITL |

## 和 Cursor / Devin 的差距（心里有数即可）

- 已有：工作区沙箱、写/shell 信任、对话+IDE、独立判题狗食路径。  
- 仍缺/后置：真 PTY、大批量 hard dogfood、AST 切块、token 上限、一键受控 shell（B4b）。  
- 北星不变：**能用来写真实项目**，不是堆功能清单。

## 一句话

闭环 = **对话下任务 → IDE 看产物 → shell/judge 验 → 失败再写**；HITL 只拦越界，不拦根内日常改测。
