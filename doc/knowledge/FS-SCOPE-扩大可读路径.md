# FS-SCOPE：扩大 Agent 可读路径

> **状态：** T0～T3 已落地（2026-12-17）  
> **计划：** [`../development/plans/2026-12-17-FS-SCOPE-扩大可读路径黑名单.md`](../development/plans/2026-12-17-FS-SCOPE-扩大可读路径黑名单.md)  
> **代码：** `app/tools/path_sandbox.py`（`resolve_read_safe`）· `fs_tools.py` · `hitl/policy.py` / `gate.py`

## 做成了什么

`list_dir` / `read_file` / `grep` 可以读 **工作根以外** 的本机普通路径。命中敏感黑名单则失败，回喂 `error:`。

写文件、`str_replace`、检索索引、`run_shell` 的 cwd、对话壳 `/workspace` HTTP **仍只允许** `WORKSPACE_ROOT` 内。

开关：`FS_SCOPE_READ_ENABLED`（默认 `true`）。设 `false` 后，读路径回到旧沙箱（只能工作根）。

## 两层不要混

| 层 | 管什么 | 本刀口径（方案 A） |
|----|--------|-------------------|
| **工具内部** `resolve_read_safe` | 这条路径能不能真正读 | 先 `resolve()` 再对黑名单；敏感路径硬拒 |
| **HITL** | 要不要问人 | 根内/根外**普通**读：`allow_auto`（不弹窗）；敏感或非法路径：`hard_deny`（不给批准按钮） |

`HITL_ENABLED=false` 时不弹窗，工具内黑名单仍然生效。  
**批准 ≠ 放开敏感路径**：方案 A 下敏感路径根本不进批准。

## 默认黑名单

- 目录段：`.ssh`、`.aws`、`.gnupg`、`.kube`
- 文件名：`id_rsa`、`id_ed25519`、`.env`（`.env.example` 仍可读）
- 后缀：`*.pem`、`*.key`
- 前缀：Windows `C:\Windows`（含 `System32`）

可用 `FS_SCOPE_READ_DENY_DIRS` / `NAMES` / `SUFFIXES` / `PREFIXES` 追加（逗号分隔）。

`grep` 扫目录时，子文件同样检查黑名单，敏感文件跳过，不读内容。

## 和邻近能力

- **WS-PATH-FIX**：只解决「工作根绝对路径说得出来」，不扩大读盘。
- **PRIV-FILTER**：打开后的内容脱敏，后置。
- 写信任仍见 [`HITL-工作根写信任.md`](HITL-工作根写信任.md)：根外写即使人批，执行层 `resolve_safe` 仍拒绝。

## 怎么验

```text
pytest tests/test_path_sandbox.py tests/test_fs_scope.py tests/test_ca6_hitl_policy.py tests/test_hitl_workspace_trust.py -q
```

手测：对工作根外普通文件调用 `read_file` 应读到正文；对临时 `.ssh` 或 `.env` 应 `error:`；对同一根外普通路径 `write_file` 仍失败。
