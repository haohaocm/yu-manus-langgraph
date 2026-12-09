# 用本 Agent 开发真实项目（操作页）

> 目标：把 `yu-manus-langgraph` 指到**真实工程目录**，连续读写改、检索、跑测。  
> 环境启停细节仍以 [`../development/项目启动清单.md`](../development/项目启动清单.md) 为准。

---

## 1. 一句话流程

1. 实验室 Qwen + bge 在跑 → 本机隧道 `18000` / `18001` → `ensure_env.ps1`  
2. `.env` 里把 **`WORKSPACE_ROOT` 改成你的工程绝对路径**（或相对本仓根的路径）  
3. 启动 `python -m app.main` → 浏览器打开 **`/` 对话壳**（侧栏会话 / Composer / HITL 内联）；也可用 `/docs`  
4. **固定同一个 thread** 续聊（对话壳侧栏会记住）；根内写文件与根内 `run_shell`（默认信任开）通常免 HITL；出逃 cwd / 黑名单仍会拦  

---

## 2. 工作区：默认沙箱 vs 真项目

| | 默认 | 真项目 |
|--|------|--------|
| `WORKSPACE_ROOT` | `artifacts/agent_workspace` | 你的仓库/工程根，例如 `D:\code\my-app` |
| Agent 能读写的范围 | 仅该目录树内 | 仅该目录树内（沙箱不变） |
| 检索默认扫哪里 | 同一棵树（`SEARCH_MODE=workspace`） | 同一棵树 |

**注意：**

- **不要**默认把 `WORKSPACE_ROOT` 设成本 Agent 仓库根，除非你真的要改本仓。  
- 改 `.env` 后**重启** `python -m app.main`（`get_settings` 有缓存）。  
- 路径出逃（`..`、根外绝对路径）执行层会拒；HITL 批准 ≠ 获得根外写权限。详见 [HITL-工作根写信任](HITL-工作根写信任.md)。

示例（`.env`）：

```env
WORKSPACE_ROOT=D:/code/my-app
SEARCH_MODE=workspace
HITL_ENABLED=true
HITL_TRUST_WORKSPACE_WRITES=true
HITL_TRUST_WORKSPACE_SHELL=true
SEARCH_INCREMENTAL=true
```

大仓可收紧索引：调 `SEARCH_IGNORE_DIRS` / `SEARCH_GLOBS` / `SEARCH_MAX_*`（见启动清单 §3）。

---

## 3. 开跑前检查（最短）

```powershell
cd "C:\Users\hhcm\Desktop\123\开发\yu-manus-langgraph"
.\scripts\ensure_env.ps1              # 缺服务且端口空闲可加 -StartMissing
.\.venv\Scripts\Activate.ps1
python -m app.main
```

| 检查 | 期望 |
|------|------|
| `http://127.0.0.1:18000/v1/models` | 200（对话） |
| `http://127.0.0.1:18001/v1/models` | 200（bge） |
| `http://127.0.0.1:8200/` | 对话壳（主入口；旧试玩见 `/stream`） |

测后：`.\scripts\stop_env.ps1`（可选 `-AlsoApp`）。

---

## 4. 怎么对话：thread / HITL / 续跑

| 概念 | 怎么用 |
|------|--------|
| **`thread_id`** | 同一次写项目任务用**同一个** id（自定义字符串即可）。换 id = 新线程，计划/记忆不共享。 |
| **查状态** | `GET /agent/threads/{thread_id}`；任务名片见 `GET /agent/tasks` |
| **流式** | `/agent/stream`（SSE）；试跑页也可 |
| **HITL 写盘** | 根内 `write_file` / `str_replace`：信任开则**免批** |
| **HITL shell** | 根内 cwd 的 `run_shell`：`HITL_TRUST_WORKSPACE_SHELL=true`（默认）则**免批**；出逃/关信任仍要批；黑名单硬拒 |
| **取消** | 按产品 Stop/取消约定清旗标后再开新跑（勿与 HITL resume 混用） |

题面建议写清验收（例如「必须接 EventSource」「pytest 一条绿」），否则容易「写得出、不好用」。

---

## 5. 写文件、检索、终端（写项目闭环）

| 步骤 | 工具 / 行为 | 备注 |
|------|-------------|------|
| 摸目录 | `list_dir` / `grep` / `semantic_search` | 查询是自然语言，不是文件夹路径 |
| 小改 | `read_file` → `str_replace` | 优先局部替换 |
| 新文件 / 大改 | `write_file` | 整文件覆盖 |
| 写后检索 | 默认 **增量刷新**（IDX-INC） | 经写工具改的文件，下次搜一般已新；壳外改盘才需要 `rebuild=true` |
| 跑测 | `run_shell`（如 `pytest`） | 看 `exit_code`；根内 cwd 默认免批 |
| 多工具同轮 | 路径感知切批 + 路径锁 | 写后立刻 list 同批一般安全 |

增量索引说明：[IDX-INC-增量索引](IDX-INC-增量索引.md)。  
路径并行说明：[工具路径感知并行](工具路径感知并行.md)。

全量重建索引（可选）：

```powershell
python -m app.search.reindex
```

---

## 6. 常见坑（对照 dogfood）

| 现象 | 处理 |
|------|------|
| 改的是沙箱目录，不是你的前端/业务仓 | 改 `WORKSPACE_ROOT` 并重启应用 |
| 首轮停在 `waiting_hitl` 且在写文件 | 确认 `HITL_TRUST_WORKSPACE_WRITES=true` 且路径在根内 |
| shell / 测试命令一直等人 | 确认 `HITL_TRUST_WORKSPACE_SHELL=true` 且 cwd 在根内；否则去 HITL 批准 |
| 检索仍旧 | 确认走了 `write_file`/`str_replace`；否则 `rebuild=true` / `reindex` |
| embedding 报错 | 先开 `18001` 隧道；本仓无 stub 回退 |
| UI 很简、没接 SSE | 题面写死验收；或单独做 FE-STATIC / 多轮 dogfood |

实战卡点记录：[DOGFOOD-1 前端重写](../records/2026-12-08-DOGFOOD-1-前端重写实战.md)。

---

## 7. 相关文档

| 文档 | 用途 |
|------|------|
| [项目启动清单](../development/项目启动清单.md) | Qwen/bge/隧道/ensure_env |
| [HITL-工作根写信任](HITL-工作根写信任.md) | 根内写免批边界 |
| [HITL-工作根shell信任](HITL-工作根shell信任.md) | 根内 run_shell 免批边界 |
| [IDX-INC-增量索引](IDX-INC-增量索引.md) | 写后检索新鲜 |
| [工具路径感知并行](工具路径感知并行.md) | 同轮多工具切批与锁 |
