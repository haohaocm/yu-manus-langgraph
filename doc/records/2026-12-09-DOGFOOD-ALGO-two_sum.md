# DOGFOOD-ALGO：两数之和全自动（shell 信任验收）

**时间：** 2026-12-09  
**目的：** 验证 `HITL_TRUST_WORKSPACE_SHELL` 落地后，写解 + 根内 `run_shell` 自测可无人值守跑完。

## 环境

| 组件 | 结果 |
|------|------|
| `ensure_env.ps1 -StartMissing` | lab Qwen/bge 冷启后 OK；本机 18000/18001 OK |
| app `:8200` | 本轮启动 |
| mcp-java `:8090` | 已在（题面未用 MCP） |

## Agent

| 项 | 值 |
|----|-----|
| `thread_id` | `algo-two-sum-dogfood-195234` |
| 题面 | 写 `outputs/two_sum.py` + 根内 `run_shell` 自测 + `terminate` |
| 耗时 | ~22s |
| `status` | **`completed`** |
| `end_reason` | 自测通过 |
| `steps` | 3 |
| HITL | **未出现 `waiting_hitl`**；`hitl_reject_count=0` |

### 步骤摘要

1. `write_file` → `outputs/two_sum.py` ok  
2. `run_shell` → `exit_code=0`，stdout `OK`（cwd=.）  
3. `terminate` success  

## 本地再验

工作区内：`python -c "from outputs.two_sum import two_sum; …"` → **LOCAL_OK**。

## 结论

相对 12-08（shell 要批后才绿）：**DF-SHELL-HITL 已消**；算法 dogfood 全自动路径可用。
