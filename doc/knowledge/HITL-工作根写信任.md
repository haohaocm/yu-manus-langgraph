# HITL：工作根内写盘信任

**配置：** `HITL_TRUST_WORKSPACE_WRITES`（默认 `true`）  
**边界：** 现有 `WORKSPACE_ROOT` + `path_sandbox.resolve_safe`（与仓库根默认分开）

## 行为

| 条件 | `write_file` / `str_replace` |
|------|------------------------------|
| 信任开 + 路径在工作根内 | `allow_auto`（免批） |
| 信任开 + 路径出逃/根外 | `need_approve`（进审批） |
| 信任关 | 一律 `need_approve` |
| `HITL_ENABLED=false` | 全部旁路 `allow_auto` |

`run_shell`：见并列开关 [HITL-工作根shell信任](HITL-工作根shell信任.md)（`HITL_TRUST_WORKSPACE_SHELL`）。  
MCP：本能力**不**改为免批。

## 两层不要混

1. **HITL 策略**：要不要问人。  
2. **路径沙箱**：能不能真正读写出根外。  

出逃即使人点批准，执行层仍可能因沙箱失败而返回 error——**批准 ≠ 开放根外写权限**（若以后要「升高权限写根外」须另开任务）。

## 相关代码

- `app/hitl/policy.py` → `_classify_write_tool` / `classify_tool_call`  
- `app/config.py` → `hitl_trust_workspace_writes`  
- 计划：`doc/development/plans/2026-12-08-HITL-工作根内信任免批.md`
