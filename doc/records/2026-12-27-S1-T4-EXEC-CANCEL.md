# S1-T4（EXEC-CANCEL 可靠停止）验收记录

- 日期：2026-12-27
- 计划文档：`doc/development/plans/2026-12-27-S1-T4-EXEC-CANCEL可靠停止.md`
- 状态：**已验收通过**

## 一、实现要点

1. 新增 `app/execution/process_runtime.py`：
   - `BoundedStreamBuffer`：线程安全分段限量缓冲，超限时保留头部上下文 + 最新尾部并写入明确截断标记，避免高速刷屏打爆内存；
   - `terminate_process_tree`：跨平台进程树强杀（Windows `taskkill /PID <pid> /T /F` + `proc.kill()` 兜底；POSIX 独立进程组 `os.killpg` 先 SIGTERM 后 SIGKILL）；
   - `ProcessRegistry` / `cancel_execution_run`：按 `run_id` 追踪活跃进程与容器清理回调，支持预取消、运行中强杀、重复取消幂等安全与多 `run_id` 并发隔离；
   - `run_managed_process`：基于 `subprocess.Popen` + 双后台读线程并行消费 `stdout` 与 `stderr`，退出后在 `finally` 中收尸进程、关闭全部管道句柄、回收读线程并注销注册表；修复外部线程强杀与主循环 `proc.poll()` 之间的取消判定竞态。
2. 接入全部执行器与运行时取消链路：
   - `LocalExecutor`、`TempCopyIsolatedRunner`、`DockerSandboxRunner` 统一改调 `run_managed_process`（容器沙箱挂载 `docker rm -f <container_name>` 清理回调）；
   - `app/runtime/cancel_registry.py`（`begin_run` / `request_cancel` / `reset_cancel_registry_for_tests`）联动调用进程注册表，使 `/agent/cancel` 直接强杀后台命令进程树与临时容器；
   - `tests/test_execution_api.py` 同步增加 `subprocess.Popen` 零启动计数。

## 二、验证结果

- 执行层与可靠停止组合：`pytest tests/test_exec_cancel.py tests/test_execution_api.py tests/test_sandbox_execution.py tests/test_shell_tools.py -q` → **24 passed, 1 skipped（真 Docker 集成标记）**
  - 海量刷屏下 `stdout`/`stderr` 并行消费无死锁、受 `max_output_chars` 上限约束且保留各自尾部与截断标记；
  - 持续输出并派生孙子进程的真实脚本在按 `run_id` 取消后 **< 5 秒**内父子进程全死无残留、注册表活跃句柄清零、重复取消幂等安全；
  - 并发另一 `run_id` 正常完成 `ExitReason.COMPLETED` 不受干扰；
  - `request_cancel` 端到端强杀进程树，预取消 `run_id` 进程启动数为 0；
  - `DockerSandboxRunner` 取消触发 `docker rm -f <container_name>`。
- 全仓离线回归（命令 A：`RUN_INTEGRATION=0`）：**1136 passed, 11 skipped, 0 failed**。
