# READ-BEFORE-EDIT：没读就改拦截（2026-12-23）

## 工作目标

做完后：Agent 想用 `str_replace` 改一个已存在的文件、或用 `write_file` 覆盖一个已存在的文件时，如果**本轮既没读过、也没自己写过**这个文件，工具层直接拒绝，回喂一条 `error: read_before_edit: …请先 read_file …`，文件不被动；读过 / 写过 / 新建文件一律放行。目的：减少「凭印象改」导致的 `old` 对不上反复重试，以及 `write_file` 整个覆盖冲掉不认识的内容。

本刀边界：只认结构化的 `read_file` 成功结果，不解析 `run_shell` 里的 `cat` 等（shell 语法不可靠，DSH 的 agent-instructions 也是同样取舍）；只要读过一次即可，不检查读的行范围是否覆盖改动处；不追踪「读后被 shell 外部改过」；只看本轮（续聊上一轮读过的不算）。

## 步骤

| 步 | 做什么（原逻辑 → 新逻辑） | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** 守卫函数 + 接入 tools 节点 ✅ 12-23（11 条新单测，离线 1001 通过） | **原**：tools 节点只拦「当前任务类型不允许的工具」（`block_disallowed_tool_calls`），写入工具在落盘前只做 `.py` 语法检查与删定义检查，不管有没有读过。**新**：在任务类型拦截之后、真正执行之前，再过一道「读后改」守卫，对末条 AI 消息里每个 `str_replace` / `write_file` 调用判断：<br>① 目标路径（统一解析成工作区内绝对路径再比较，`a.py` / `./a.py` / 绝对路径视为同一文件）**不存在** → 放行（新建；`str_replace` 不存在时由工具自己报错）；<br>② 本轮已有对该路径**成功**的 `read_file`（结果不以 `error` 开头）→ 放行；<br>③ 本轮已对该路径**成功写入**过（复用 `changed_paths`：自己写的内容视为已知）→ 放行；<br>④ ~~同批先读后改放行~~（12-23 编码时修正）：同一条 AI 消息里的 `read_file` **不算读过**——改动内容是在看到读取结果之前写好的，仍是盲写；读照常执行、改被挡回，下一步模型同时看到文件内容与提示再重改，只多一步；<br>⑤ 都不满足 → 摘掉该调用，回喂 `error: read_before_edit: {path} exists but was not read in this turn; call read_file on it first, then retry the edit.`，其余调用照常执行；<br>开关 `READ_BEFORE_EDIT_ENABLED`（默认 true），关时完全不拦。日志 `stepN : read_before_edit_blocked=[path…]`。 | 没读就改被挡回且文件不变；读过 / 写过 / 新建不受影响；同批先读后改的「改」被挡回 | `pytest tests/test_read_before_edit.py -q`：五个分支各一例 + 路径写法归一 + 读失败（error）不算读 + 开关关不拦 + 被拦调用与放行调用混在一批时只摘被拦的；离线全量不回退 |
| **T1** 评测指标 + 提示词一句 ✅ 12-23（3 条新单测；write_file 说明同步改为「更早一步读过」口径；离线 1016 通过，15 条 bge 失败因实验室服务未开） | **原**：评测报告不统计此类拦截；`write_file` 工具说明里已有「覆盖前先 read_file」的软提示，`str_replace` 没有。**新**：`extract_metrics` 新增 `read_before_edit_blocks`（数 `error: read_before_edit` 的工具结果），报告写入守卫行展示；`str_replace` 工具说明补一句「目标文件须本轮读过」，让模型事先就知道规则而不是撞墙后才知道。 | 今晚总回归能看到被挡次数与是否因此多走步 | 单测：构造含拦截 ToolMessage 的消息列表，指标计数正确；工具说明含关键句 |
| **T2** 真模型验收（并入今晚 REGRESS-ALL）✅ 12-23 路由 36 次运行无误拦；全本地 feature_across_modules 被拦 4 次后读完再改通过（恢复路径真实案例）；repeat 2 平均 7.8 步，单题两次相差 15 步，+1 步判为随机波动（[记录](../../records/2026-12-23-REGRESS-ALL.md)） | 不改代码。看评测报告：拦截次数、被拦后是否读完再改成功、通过率与平均步数是否不回退。 | 守卫在真实任务里只挡该挡的 | 读今晚总回归报告 |

**涉及函数**

- 新增 `app/tools/read_before_edit.py`：`block_unread_edits`（守卫主函数，返回值与 `block_disallowed_tool_calls` 同形：执行用 state、拦截 ToolMessage、被拦路径）、`_read_paths`（本轮成功读过的路径集合）、`_norm_path`（路径归一）
- `app/graph/nodes.py`：`make_tools_node` 的 `tools_node`（接在任务类型拦截之后）、`_current_turn_messages`（复用取本轮消息）
- `app/evaluation/completion_judge.py`：`changed_paths`（复用）
- `app/tools/path_sandbox.py`：`resolve_safe`（复用做路径归一）
- `app/tools/fs_write.py`：`str_replace` 工具说明
- `app/config.py`：`Settings.read_before_edit_enabled`；`.env.example`
- `evals/eng/runner.py`：`extract_metrics`；`evals/eng/report.py`：汇总与写入守卫行
- 新增 `tests/test_read_before_edit.py`

请确认后我再开始编码（建议 T0、T1 连做，T2 并入今晚回归）。
