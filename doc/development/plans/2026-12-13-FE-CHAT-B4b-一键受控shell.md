# FE-CHAT-B4b：IDE 一键受控 shell（非真 PTY）

**日期：** 2026-12-13  
**状态：** ✅ 步骤 1～3 完成

## 1. 背景与目标

IDE 底栏已能**展示** Agent 跑过的命令摘要，人还不能自己下命令。B4b 补上：**人在底栏输入 → 点运行 → 后端受控执行 → 输出贴回面板**。

**目标（做完后系统能怎样）：**

- 用户在对话壳底栏输入一条命令（默认 cwd=`.`），点「运行」即可看到 exit_code / stdout / stderr。  
- 执行与 Agent 的 `run_shell` **同一沙箱**（`WORKSPACE_ROOT` + `resolve_safe` + 超时 + 黑名单）。  
- **不经 LLM / 不经 Agent 图**；HTTP 直达执行函数。

**非目标：**

- 真 PTY、交互式输入、彩色终端、多标签会话  
- 流式逐字符输出（MVP 一次返回全文即可）  
- 改 HITL 策略语义、改 Agent 工具列表  

## 2. 现状

| 已有 | 缺口 |
|------|------|
| `run_shell_safe`（`app/tools/shell_tools.py`） | 无「人点运行」的 HTTP |
| `/workspace/tree|file`（`app/api/workspace.py`） | 无 `/workspace/shell` |
| HITL shell 黑名单（`policy._match_shell_blacklist`） | 人点命令须复用，避免绕过 |
| 底栏命令输出（`chat.js` 聚合 SSE） | 无输入框 + Run 按钮 |

## 3. 步骤表

### 步骤 1 — 后端 API（薄，但不是「裸口」）

| | |
|--|--|
| **做什么** | 在 `workspace` 路由增加 `POST /workspace/shell` |
| **工作目标** | **能力：** HTTP 触发与 Agent 同内核的受控执行。<br>**概念：** 接口门 ≠ Agent 工具门；共用 `run_shell_safe`。<br>**I/O：** 入参 `{ command, working_directory="." }`；出参 `{ ok, exit_code, timed_out, stdout, stderr, cwd, error? }`；出逃/空命令 4xx；黑名单命中 403。<br>**边界：** 不走 HITL 弹窗（人已主动点运行）；仍硬拒黑名单；不启真 PTY。<br>**前后：** 交给步骤 2 前端调用。 |
| **如何测试** | `pytest`：根内 `echo`/`python -c` 类命令绿；`..` cwd → 403；黑名单片段 → 403；空 command → 400。 |

### 步骤 2 — 前端底栏

| | |
|--|--|
| **做什么** | 命令输出面板增加：输入框、可选 cwd（默认 `.`）、「运行」按钮；结果追加到面板 |
| **工作目标** | **能力：** 人不经对话即可自测（如 `scripts\run_tests.cmd`）。<br>**概念：** 前端只调 API，不假装自己是 shell。<br>**I/O：** `fetch POST /workspace/shell`；运行中禁用按钮；失败展示 `error`/`detail`。<br>**边界：** 不做命令历史云同步、不做多会话终端。<br>**前后：** 依赖步骤 1。 |
| **如何测试** | 手工：打开 `/`，在 Spring 或默认沙箱根下跑一条短命令；出逃 cwd 应失败提示。 |

### 步骤 3 — 文档与验收

| | |
|--|--|
| **做什么** | 更新 `FE-CHAT-B-IDE壳.md`；待办/归档一行；可选示例按钮 |
| **工作目标** | 后人知道「人点 shell」与「Agent run_shell」的关系 |
| **如何测试** | 知识页有 API 表；验收清单全勾 |

## 4. 涉及文件

| 路径 | 动作 |
|------|------|
| `app/api/workspace.py` | 新增 shell endpoint + 请求体模型 |
| `app/hitl/policy.py`（或抽出共享函数） | **复用**黑名单匹配，避免复制粘贴分叉 |
| `tests/test_workspace_*.py`（新建或扩展） | API 单测 |
| `app/static/chat/chat.js` / `chat.css` / `index.html` | 输入区 + Run + 结果渲染 |
| `doc/knowledge/FE-CHAT-B-IDE壳.md` | 补 B4b 说明 |

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 人点命令绕过 Agent HITL | 黑名单仍硬拒；cwd 沙箱；本机开发场景可接受 |
| 超时过短 | 沿用 `SHELL_TIMEOUT_SEC`；前端提示 timed_out |
| 前端为主、后端「只露口」误解 | 后端必须挂沙箱+黑名单+单测，工作量小但不可省 |

回滚：删 route + 前端输入区即可；不影响 Agent `run_shell`。

## 6. 验收清单

- [x] `POST /workspace/shell` 根内命令返回 exit_code/输出  
- [x] 出逃 cwd / 黑名单 → 拒绝  
- [x] 底栏可输入并点运行，结果可见  
- [x] 不经 LLM；无真 PTY  
- [x] 知识页已更新  
- [x] 步骤 2 前端 + 步骤 3 收口归档  
- [x] 验收标准见知识页「验收（B4b）」与 [记录](../../records/2026-12-13-FE-CHAT-B4b.md)

## 7. 对你理解的纠偏（写入计划备查）

> 「修改主要在前端，后端只需要暴露一个接口」——**比例上对（前端 UI 更多），后端不是裸口**：必须调用 `run_shell_safe` + 复用黑名单 + 单测。体量上后端大约 1 个 endpoint + 测，前端是面板交互。

## 8. 等待确认

请确认后我再开始编码（可说「同意 B4b」或「先做步骤 1」）。
