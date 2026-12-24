# MCP-PAR：MCP 批调用并发（Python 客户端 + Java 网关）（2026-12-23）

## 工作目标

做完后：模型用 `mcp_call_many` 一次调多个 MCP 工具时，**彼此独立的只读调用同时执行**，总耗时从「各笔之和」降到「最慢那一笔」；任一笔报错或超时只记在它自己那一项，其它照常返回；结果按传入顺序排列，返回 JSON 结构不变。读写混合时**以写为分隔线分段**：例如 `[读A, 读B, 写C, 读D, 读E]` → {A,B} 并发 → C 单独执行 → {D,E} 并发；每笔写前的读都已完成、写后的读都在写完才开始，读写先后不变（读之间互换顺序无副作用，所以可并发）。判断不了是否只读的一律当写。

并发分两处落地（用户要求借此学习 Java 多线程）：
- **Java 网关 `mcp-java`** 新增元工具 `gateway_call_many`：一次请求带一批调用，网关内部用 Java 21 虚拟线程 + `CompletableFuture` 并发执行，一个 HTTP 往返搞定；
- **Python 客户端** `mcp_call_many`：网关有 `gateway_call_many` 就整批转交给它；没有（旧网关）就在 Python 侧用线程池并发、每笔各开会话，作为兜底。

本刀边界：不做鉴权；不改 HITL 审批规则；不改 MCP SDK 版本与传输方式；模型分多次单独调 `mcp_call` 的并发仍由 tools 节点的路径感知切批负责。

## 现状（读代码结论）

- **Python**：`call_mcp_many_serial` 逐笔串行；单笔异常已按项隔离（`ok=false`）——缺的只是并发。`McpGatewayClient.call_tool` 每次调用自建会话，可安全多线程调用。
- **Java 网关**（`Desktop\123\开发\mcp-java`，Spring Boot 3.5 + Java 21 + MCP Java SDK 0.17，`McpSyncServer` + WebMVC Streamable HTTP）：
  - 每个 HTTP 请求由 Tomcat 线程池的一个线程处理，**不同请求之间本来就是并发的**；共享数据（`ToolRegistry.tools`、`UsageRecorder` 各统计表）已用 `ConcurrentHashMap` / `LongAdder` / `AtomicLong` / `synchronized` 保护，可安全并发。
  - 缺的是「**一个请求里带一批调用并在网关内部并发执行**」的能力；工具执行入口为 `ToolRegistry.invokeForCaller`（含用量采集）。
  - 目录**没有 git**，改动前需先 `git init` 建基线或整目录备份。
- HITL 已有「整批是否全部像只读」判定（`_classify_by_args_and_schema` 返回 ALLOW_AUTO），可复用为 Python 侧并发条件。

## 步骤

| 步 | 做什么（原逻辑 → 新逻辑） | 工作目标 | 如何测试 |
|---|---|---|---|
| **J0** 网关 `gateway_call_many` 元工具 ✅ | **原**：网关只有单笔 `tools/call`，一批调用 = 客户端发 N 个请求。**新**：在 `GatewayMetaToolFactory` 加只读元工具 `gateway_call_many`，入参 `{"calls":[{"name","arguments"}...], "parallel": true}`：<br>① 先逐项校验（缺 name、不存在、已停用、元工具自身 → 该项直接记失败，不执行）；<br>② `parallel=false` 或合格不足 2 笔 → 当前线程按顺序逐笔调 `invokeForCaller`；<br>③ 否则用**虚拟线程执行器**（`Executors.newVirtualThreadPerTaskExecutor()`）为每笔提交一个 `CompletableFuture.supplyAsync`，用 `Semaphore` 限制同时执行数（配置 `mcpjava.call-many.max-concurrency`，默认 8），每笔 `orTimeout`（默认取该工具超时 + 1 s，封顶 `mcpjava.call-many.timeout-ms`），`handle` 把异常 / 超时转成该项 `ok=false`；`allOf().join()` 等全部完成后**按原下标**组装结果；<br>每笔仍走 `invokeForCaller`，用量统计按内层工具各记一条，调用方身份沿用本次请求。 | 一次请求并发执行一批；单笔失败 / 超时不拖垮整批；顺序不变；用量统计不丢 | JUnit `GatewayCallManyTest`：4 个各 sleep 300 ms 的假工具并发总耗时 < 600 ms；一笔抛错一笔超时其余 ok；结果顺序与入参一致；`parallel=false` 时顺序执行；不存在 / 停用工具不执行；并发 50 笔后 `UsageRecorder` 总调用数恰为 50（无丢计数）；`mvnw test` 全绿 |
| **J1** 请求线程改虚拟线程（可选，学习向）✅<br>实施补充：压测发现另外两个瓶颈——Tomcat `accept-count`（默认 100，突发连接被拒、Windows 退避重试）调到 1000；Reactor 虚拟线程版仍有 10×核数（240）并发闸门，放宽到 1000（`reactor.schedulers.defaultBoundedElasticSize`）。400 笔 × 1 s：2150 ms → 1160 ms | **原**：一次 `tools/call` 经过两段平台线程池——Tomcat 线程（默认最多 200）收 HTTP 请求，MCP SDK 再把同步工具 handler 丢到 Reactor `boundedElastic` 池（上限 10×CPU 核数，日志线程名 `boundedElastic-N`）执行；HTTP 类工具阻塞等待期间一直占着平台线程，满了就排队。**新**：两段都换成虚拟线程——`spring.threads.virtual.enabled: true`（Tomcat）+ 启动参数 / 系统属性 `reactor.schedulers.defaultBoundedElasticOnVirtualThreads=true`（Reactor 3.7.9 支持）；检查 `synchronized` 包住阻塞 I/O 的地方（会「钉住」载体线程），有则改 `ReentrantLock`；**仍保留**限流与超时（线程不再是瓶颈后，要靠信号量保护下游）。 | 理解虚拟线程与「钉住」问题；工具执行线程名从 `boundedElastic-N` 变成虚拟线程；慢工具多时不再因线程池满而排队 | 现有测试全绿；日志 / 测试断言工具执行线程 `isVirtual()`；压测脚本并发 200 个慢工具调用（每个 sleep 1 s），对比开关前后总耗时 |
| **T0** Python `mcp_call_many` 优先网关批调用 + 本地兜底并发 ✅ | **原**：一律 `call_mcp_many_serial` 串行，`mode=serial`。**新**：先做原有逐项校验；然后：<br>① 开关 `MCP_PAR_ENABLED=false` 或合格不足 2 笔 → 原串行；<br>② **分段**（新函数 `_segment_calls`）：逐笔用 HITL 判定标「读 / 写」（判断不了算写），按原顺序扫描——连续的读归入同一「读段」，每笔写单独成「写段」；<br>③ **按段顺序执行**，前一段全部完成才开始下一段：写段 → 当前线程直接 `call_tool`；读段只有 1 笔 → 直接调用；读段 ≥ 2 笔 → 网关目录有 `gateway_call_many` 则整段一次转交（Java 侧并发），否则 Python `ThreadPoolExecutor`（`MCP_PAR_MAX_WORKERS`，默认 4）并发，每笔独立 try/except + 超时；<br>④ 所有结果带原下标，最后按下标排序；`mode` 取 `serial`（无并发段）/ `parallel`（Python 线程池）/ `gateway_parallel`（用了网关批调用），并附 `segments`（如 `["R2","W1","R2"]`）便于排查；<br>工具说明改为「连续只读调用并发执行；可能修改的调用作为分隔点按原顺序执行」。 | 新网关一次往返一段；旧网关也能并发；读写先后严格保持 | `pytest tests/test_mcp_par.py -q`：假网关 sleep 0.3 s，4 笔只读并发 < 0.6 s 且顺序正确；`[R,R,W,R,R]` 分成 3 段、W 开始时前两读已完成且后两读未开始（用时间戳断言）、总耗时约 3×0.3 s；有 `gateway_call_many` 时每个读段只调用它一次；一笔异常其余 ok；无法判定的工具当写；开关关走串行；离线全量不回退 |
| **T1** 端到端烟测 ✅<br>`scripts/mcp_par_smoke.py`：5 笔 [http_get×2, text_transform, http_get×2]（慢服务 1 s），串行 4.16 s → 本地并发 2.07 s / 网关并发 2.05 s，分段 R2,W1,R2，结果一致；网关用量 20 = 4 轮 × 5 笔 | 不改代码。启动 `mcp-java`（`启动.bat`，:8090），`MCP_ENABLED=true`，用 Python 客户端分别跑串行 / Python 并发 / 网关并发三种模式各一批 3～4 笔只读调用，对比耗时与结果；测完关网关。 | 真实网关下三种模式结果一致、并发明显更快 | 脚本输出三种模式耗时表 |

**涉及函数**

- Java `mcp-java`：`mcp/GatewayMetaToolFactory`（`specifications` 加入 `callMany()`；新方法 `callMany`）、新增 `mcp/CallManyExecutor`（并发执行核心：校验、信号量、超时、按序组装）、`tools/ToolRegistry.invokeForCaller`（复用）、`usage/UsageRecorder`（复用，验证无丢计数）、`application.yml`（`mcpjava.call-many.*`、J1 的 `spring.threads.virtual.enabled`）、新增测试 `GatewayCallManyTest`
- Python：`app/tools/mcp_dynamic.py`（`call_mcp_many_serial` 保留；新增 `call_mcp_many`、`_validate_call`、`_segment_calls`、`_run_read_segment`；`make_mcp_dynamic_tools` 内 `mcp_call_many` 改调新函数并更新说明）、`app/hitl/policy.py::_classify_by_args_and_schema`（复用）、`app/config.py`（`mcp_par_enabled`、`mcp_par_max_workers`）、`.env.example`、新增 `tests/test_mcp_par.py`

## Java 并发学习点（对照代码）

| 概念 | 在哪用到 | 要点 |
|---|---|---|
| 虚拟线程 `Executors.newVirtualThreadPerTaskExecutor()` | J0 执行器、J1 请求线程 | 每个任务一个轻量线程，阻塞 I/O 时自动让出底层平台线程；适合「等网络」的工具调用 |
| `CompletableFuture.supplyAsync / allOf / join` | J0 并发提交与等待 | 提交 N 个异步任务，`allOf` 等全部完成；比手写 `Future.get()` 循环更易组合 |
| `orTimeout` + `handle` | J0 单笔超时与异常隔离 | 超时变成 `TimeoutException`，`handle` 把成功 / 失败统一转成结果项，单笔失败不抛到整批 |
| `Semaphore` | J0 限流 | 虚拟线程很便宜，但下游 HTTP 服务扛不住无限并发，用信号量控制同时执行数 |
| `ConcurrentHashMap` / `LongAdder` / `AtomicLong` CAS | 现有 `UsageRecorder` | 已有代码就是线程安全计数的教材；J0 测试验证并发 50 笔无丢计数 |
| `synchronized` 与虚拟线程「钉住」 | J1 检查 | `synchronized` 块里做阻塞 I/O 会钉住平台线程，抵消虚拟线程收益，需改 `ReentrantLock` |

## 建议顺序

J0 → T0 → T1（J1 可选）。改 `mcp-java` 前先 `git init` 建基线提交，方便对照学习与回退。

请确认后我再开始编码。
