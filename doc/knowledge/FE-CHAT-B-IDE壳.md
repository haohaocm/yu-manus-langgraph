# FE-CHAT-B：IDE 壳

**入口：** 仍为 `http://127.0.0.1:8200/`（对话 + 右栏工作区）  
**对标：** Cursor / Devin「左聊右码」  
**明天学：** LEARN-CODELOOP（写项目闭环口述）

## 布局

| 区域 | 作用 |
|------|------|
| 左 | 会话列表 |
| 中 | DSH 对话（用户右 / AI 左 / 思考折叠） |
| 右 | 文件树 + Monaco（CDN；失败降级 textarea） |
| 底 | 命令输出面板（聚合 SSE）+ **一键受控 shell**（cwd / 命令 / 运行） |

## API

- `GET /workspace/tree?path=` — 列目录（JSON）  
- `GET /workspace/file?path=` — 读文本  
- `PUT /workspace/file` — 根内保存（UTF-8）  
- `POST /workspace/shell` — **人点**受控 shell（B4b 步骤 1；不经 LLM）  
出逃 → 403。与 Agent 工具同一 `WORKSPACE_ROOT`。

### `POST /workspace/shell` 契约

**入参（JSON）：**

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `command` | string | 是 | 命令行 |
| `working_directory` | string | 否 | 相对工作根的 cwd，默认 `"."` |

**出参（200）：**

| 字段 | 类型 | 说明 |
|------|------|------|
| `ok` | bool | 已成功发起并完成受控执行（含 exit_code≠0 仍为 true） |
| `exit_code` | int | 进程退出码 |
| `timed_out` | bool | 是否超时 |
| `stdout` | string | 标准输出（可能截断） |
| `stderr` | string | 标准错误（可能截断） |
| `cwd` | string | 请求的相对 cwd |
| `command` | string | 实际执行的命令 |

**错误：** 空命令 → 400/422；cwd 出逃 / 黑名单 → **403**；目录不存在等 → 400。

## 联动

- HITL / 过程中的 path 可点开到编辑器  
- Agent `run_shell` 等结果进底栏输出面板  
- **B4b：** 底栏 `termCwd` + `termCmd` +「运行」→ `POST /workspace/shell`（不经 LLM）  

计划：[`../development/plans/2026-12-09-FE-CHAT-B-IDE壳.md`](../development/plans/2026-12-09-FE-CHAT-B-IDE壳.md)；B4b：[`../development/plans/2026-12-13-FE-CHAT-B4b-一键受控shell.md`](../development/plans/2026-12-13-FE-CHAT-B4b-一键受控shell.md)

## 验收（B4b 成功标准）

| # | 怎么验 | 期望 |
|---|--------|------|
| A | `pytest tests/test_workspace_api.py tests/test_fe_chat_shell.py -q` | 全绿 |
| B | 启动应用打开 `/`，底栏可见 cwd / 命令框 /「运行」 | 有控件 |
| C | 命令：`python -c "print('b4b')"`，cwd=`.`，点运行 | 面板出现 `exit_code=0` 且含 `b4b` |
| D | cwd 填 `../` 再跑任意命令 | 面板 `[shell] fail 403` |
| E | 命令含 `rm -rf` | 面板 fail 403 / blacklist |
| F | 不要求启真模型；确认请求未走 `/agent/*` | 仅 `/workspace/shell` |
