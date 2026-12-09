# HITL：工作根内 shell 信任

**配置：** `HITL_TRUST_WORKSPACE_SHELL`（默认 `true`）  
**对照：** [HITL-工作根写信任](HITL-工作根写信任.md)（只管 write/str_replace）

## 行为

| 条件 | `run_shell` |
|------|-------------|
| 信任开 + `working_directory`（缺省 `.`）在工作根内 + **非**黑名单 | `allow_auto` |
| 信任开 + cwd 出逃 / 无法 resolve | `need_approve` |
| 命令命中 shell 黑名单 | **`hard_deny`**（与信任开关无关） |
| 信任关 | 非黑名单一律 `need_approve` |
| `HITL_ENABLED=false` | 全部旁路 |

## 两开关独立

| 开关 | 作用对象 |
|------|----------|
| `HITL_TRUST_WORKSPACE_WRITES` | `write_file` / `str_replace` |
| `HITL_TRUST_WORKSPACE_SHELL` | `run_shell` |

写信任开、shell 信任关时：可免批写文件，跑测仍要批（12-08 晚间联调即此态）。

## 相关代码

- `app/hitl/policy.py` → `_classify_shell_tool` / `classify_tool_call`
- `app/config.py` → `hitl_trust_workspace_shell`
- 计划：`doc/development/plans/2026-12-09-HITL-SHELL-TRUST-工作根内shell信任.md`
