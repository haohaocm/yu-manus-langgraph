# WS-PATH-FIX（2026-12-14）

**状态：** ✅ W1～W4 完成  
**计划：** [`../development/plans/2026-12-14-WS-PATH-FIX-工作区绝对路径问答.md`](../development/plans/2026-12-14-WS-PATH-FIX-工作区绝对路径问答.md)

## 做了什么

| 步 | 内容 |
|----|------|
| W1 | 只读工具 `workspace_info`（`workspace_root_abs` 等）+ loader/HITL |
| W2 | `NEXT_STEP_PROMPT`：路径问答强制调工具；区分相对操作 vs 绝对根 |
| W3 | reason 注入一行 `[workspace] abs=...` |
| W4 | 真模型烟测 |

## W4 烟测

| 项 | 结果 |
|----|------|
| 环境 | `ensure_env -StartMissing`：Qwen/bge + 隧道 OK |
| 用户问 | 「你的工作目录的绝对路径是什么？请只回答真实绝对路径。」 |
| status | **completed**（steps=2） |
| 调用 | **workspace_info** |
| abs_root | `...\yu-manus-langgraph\artifacts\agent_workspace` |
| 答案 | 含上述绝对路径 |
| 坏话术 | 无「没有绝对路径」 |
| 产物 | `artifacts/ws_path_fix_smoke.json` |

## 测后

- 跑 `stop_env.ps1`（关实验室模型等）
