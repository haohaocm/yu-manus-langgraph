# 自测-WS-MORE：FastAPI RealWorld 真工程（2026-12-13）

**状态：** ✅ A+B+C+D 全部收口（D：env 已停、沙箱根已恢复、records 已写）  
**前置已做：**  
- `gothinkster/fastapi-realworld-example-app` **404** → 已改 clone 社区常用实现 [`nsidnev/fastapi-realworld-example-app`](https://github.com/nsidnev/fastapi-realworld-example-app) → `C:\Users\hhcm\Desktop\123\开发\fastapi-realworld-example-app`  
- `WORKSPACE_ROOT` **已恢复**为 `artifacts/agent_workspace`（Spring 对准已解除）

## 1. 背景与目标

在**更大、更真**的 Python 工程上再压一轮：Agent 改业务相关文件 → 受控命令验收 → 少 HITL。  
巩固「改根 + 写项目闭环」，不是再堆算法题。

**非目标：** 一次跑通整套 Conduit/Postgres 全量套件；不上真 PTY；不改 Agent 图结构。

## 2. 现状

| 项 | 状态 |
|----|------|
| RealWorld 源码 | 已在本机 `...\开发\fastapi-realworld-example-app`（Poetry + Postgres 依赖） |
| 默认沙箱根 | 已恢复 `artifacts/agent_workspace` |
| B4b 一键 shell | 已可用 |
| 全量 `pytest` | 通常要 Postgres + `.env`；本切片**不强制**全绿套件 |

## 3. 步骤表

### 步骤 A — 对准工作根

| | |
|--|--|
| **做什么** | `.env` 设 `WORKSPACE_ROOT=C:/Users/hhcm/Desktop/123/开发/fastapi-realworld-example-app`，必要时 `SHELL_TIMEOUT_SEC=180`，**重启**应用 |
| **工作目标** | Agent / 一键 shell / 文件树都对准 RealWorld；沙箱边界仍是该工程根。改完须重启（settings 缓存）。 |
| **如何测试** | `GET /workspace/tree` 能看到 `app/`、`tests/`、`pyproject.toml` |

### 步骤 B — 选定可验收的小改（无 DB）

| | |
|--|--|
| **做什么** | 约定 Agent 任务：改一处**不依赖 Postgres 即可验**的业务/文案，例如 OpenAPI `title`/`description`（`app` 启动配置或 `main` 里 FastAPI 实例字段），或 README/模块说明 + 用 `python -c` / `compileall` 做语法自检 |
| **工作目标** | **能力：** 真目录多文件工程上完成「改→验」。**概念：** MORE ≠ 必须全量 pytest；先保证闭环可绿。**I/O：** 明确期望字符串/字段；shell 成功准则写清（exit_code=0）。**边界：** 本步不做 docker 起库、不做 Conduit 全套。**前后：** 依赖 A。 |
| **如何测试** | Agent `completed`、无多余 HITL；磁盘上改动可见；约定命令 exit 0 |

### 步骤 C —（可选加强）依赖就绪后再跑单测子集

| | |
|--|--|
| **做什么** | 若本机已有 Docker/Postgres：按仓库 README 起库、`poetry install`、再让 Agent 跑**一条**针对性 pytest |
| **工作目标** | 更接近真实 CI；失败则记卡点进 records，不阻塞 A+B 收口 |
| **如何测试** | 选定测试文件绿；超时则放大 `SHELL_TIMEOUT_SEC` 或缩题 |

### 步骤 D — 收工

| | |
|--|--|
| **做什么** | `stop_env -AlsoApp`；写 records；待办/归档；**可选**再恢复 `WORKSPACE_ROOT=artifacts/agent_workspace` |
| **如何测试** | 端口 down；记录含 status / HITL / 命令结果 |

## 4. 涉及文件

- 业务工程：`C:\Users\hhcm\Desktop\123\开发\fastapi-realworld-example-app\`（Agent 改）  
- Agent：`yu-manus-langgraph/.env`（临时改根）  
- `doc/records/2026-12-13-自测-WS-MORE.md`（测后）  
- 待办 / 归档  

## 5. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 全量测要 Postgres | A+B 用不依赖 DB 的验收；C 可选 |
| Poetry 环境未装 | B 用系统/`py` 做 compileall；或先 `poetry install` 再 C |
| 改根忘记恢复 | 步骤 D 明确可选恢复沙箱根 |

回滚：`.env` 改回 `artifacts/agent_workspace` 并重启；RealWorld 目录可保留。

## 6. 验收清单（MORE 成功标准）

- [x] `/workspace/tree` 根为 RealWorld 工程  
- [x] Agent 完成约定小改，`completed`，无意外 HITL  
- [x] 约定验收命令 `exit_code=0`（Agent shell）  
- [x] 有 records；测后环境已停；沙箱根已恢复  
- [x] （可选 C）至少 1 条工程 pytest 绿 — registration + jwt 子集 **4 passed**；见 [MORE-C 记录](../../records/2026-12-13-自测-WS-MORE-C.md)

## 7. 等待确认

请确认后我再开始编码/启环境跑 MORE（可说「同意 MORE」或「先做 A+B，跳过 C」）。
