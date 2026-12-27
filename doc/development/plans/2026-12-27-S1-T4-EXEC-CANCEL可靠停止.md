# S1-T4：EXEC-CANCEL 可靠停止开发计划

> 对应总计划：`doc/development/plans/2026-12-26-Harness分阶段开发计划.md`（S1 / T4）

## 一、工作目标

1. **做完后系统能怎样**：命令执行底层统一改为 `Popen` + 双线程并行消费 `stdout`/`stderr`，通过分段限量缓冲（`BoundedStreamBuffer`）控制内存上限并**保留尾部输出与明确截断标记**；按 `run_id` 登记活跃进程树与容器清理句柄，收到取消请求（含 `/agent/cancel`）后在跨平台（Windows `taskkill /T /F`、POSIX `killpg`）5 秒内终止整棵进程树、执行容器强清并关闭全部管道句柄；重复取消安全，且绝不影响其他 `run_id` 并发运行。
2. **本刀边界（故意不做）**：不改前端 SSE 取消按钮协议（复用现有 `/agent/cancel` → `request_cancel` 链路自动获得进程树强杀能力）；不做跨进程分布式取消（保留单进程内存注册表）。

## 二、步骤表

| 步骤 | 做什么（原来逻辑 → 改为何逻辑） | 工作目标 | 如何测试 | 涉及函数 |
|---|---|---|---|---|
| 1 | **原来**：`LocalExecutor`、`TempCopyIsolatedRunner`、`DockerSandboxRunner` 用 `subprocess.run(capture_output=True)` 阻塞整段读取，可能内存打爆，且 `request_cancel` 只置内存标志、不杀进程树。<br>**改为**：新增 `app/execution/process_runtime.py`，实现 `BoundedStreamBuffer`（分段限量、保留头部+尾部与截断标记）、`ProcessRegistry`（按 `run_id` 管理活跃进程与容器清理回调）、跨平台 `terminate_process_tree`、`cancel_execution_run` 与并行消费 `run_managed_process`。 | 实现防 OOM、防管道死锁、跨平台整棵进程树强杀与零句柄泄漏。 | 用持续高速输出且派生子进程的真实测试脚本，验证输出受上限约束且保留尾部、取消后 5 秒内父子进程全死、重复取消幂等、并发另一 `run_id` 正常跑完。 | `app/execution/process_runtime.py`: `BoundedStreamBuffer`, `ProcessRegistry`, `terminate_process_tree`, `cancel_execution_run`, `run_managed_process` |
| 2 | **原来**：三个执行器各自调 `subprocess.run`，取消旗标与命令执行割裂。<br>**改为**：`LocalExecutor`、`TempCopyIsolatedRunner`、`DockerSandboxRunner` 统一改调 `run_managed_process`（容器传入 `docker rm -f` 清理回调）；`CommandExecutor` 支持提前检查已取消并保留 `RawProcessOutcome.truncated`；`app/runtime/cancel_registry.py` 的 `request_cancel` 联动调用 `cancel_execution_run`。 | 打通 API `/agent/cancel` 到操作系统进程树及临时容器的端到端停止链路。 | 运行 `tests/test_exec_cancel.py` 及既有 `test_execution_api.py`、`test_sandbox_execution.py`、`test_shell_tools.py`、`test_cancel_registry` 相关用例。 | `app/execution/{types,local,isolated,docker_runner}.py`；`app/runtime/cancel_registry.py`: `request_cancel` |
