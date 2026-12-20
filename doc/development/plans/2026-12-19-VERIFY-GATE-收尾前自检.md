# VERIFY-GATE：收尾前自检

## 工作目标

TOOLCALL-ROBUST 之后回归 8/12，剩余失败里有一类是「没干完就收尾」：

- 没读文件就凭猜测 `str_replace`，4 次全部 `old text not found`，然后直接 terminate（`feature_across_modules` ×2）
- 只读了文件、一行没改就收尾（`fix_import_error#1`）
- 改完没跑测试就收尾，测试其实挂着

做完后：

- `str_replace` 没命中时，错误里直接提示「先 `read_file` 复制原文」，并给出文件里最接近的一行，让下一次能对上。
- **改代码类任务（task_type=edit）收尾前过一道门禁**，只看本轮：
  1. 本轮至少有一次成功的 `write_file` / `str_replace`（`ok` 结果）；
  2. 工作区有测试（或题面提到测试）时，**最后一次写入之后**要跑过一次测试命令且 `exit_code=0`。
  
  不满足就不进 summarize，回喂一条具体原因（缺写入 / 测试没跑 / 测试挂了 + 最后几行输出）让模型继续；**同一轮最多挡 2 次**，之后放行并在总结里如实说明没验证通过。
- 问答、探索类任务不受影响；开关可关。

**本刀不做**：不启用旧的「计划全 done」门禁（`plan_verify_task_enabled` 保持默认关）；不用 LLM 当裁判；不处理「逻辑写错」这类模型能力问题。

## 现状定位

| 位置 | 现状 | 缺口 |
|------|------|------|
| `app/evaluation/verify_task.py` `verify_task` | 查计划进度、测试证据、指定文件 | 不查「本轮有没有成功写入」；扫全部历史而非本轮；测试证据不要求在最后一次写入之后 |
| `app/graph/nodes.py` `make_verify_task_node` | 失败就回 reason | 没有次数上限（只靠步数预算兜底）；默认整个门禁关闭 |
| `app/tools/fs_write.py` `str_replace_safe` | 没命中返回 `error: old text not found` | 不提示先读、不给最接近的行 |

## 步骤

| 步 | 做什么 | 工作目标 | 如何测试 |
|----|--------|----------|----------|
| **T0 str_replace 没命中提示** | `str_replace_safe` 没命中时：错误里加「先 `read_file` 并逐字复制 old（含缩进）」；用 `difflib` 找文件里和 `old` 首行最接近的一行，附上行号和内容 | 猜错原文的模型下一次能对上 | 单测：没命中时错误含 read_file 提示与最接近行；空文件、完全不相似时不崩 |
| **T1 改代码任务的收尾门禁** | `verify_task.py` 新增 `verify_edit_evidence(turn_messages, workspace)`：只看本轮（复用 `_current_turn_messages`）；检查本轮有 ok 写入；工作区含 `test_*.py` / `tests/` 或题面含「测试 / pytest」时，要求最后一次 ok 写入之后有 `run_shell` 测试且 `exit_code=0`。`make_verify_task_node` 在 task_type=edit 且新开关开时调用；失败回喂 `[verify_edit_failed] <原因>`（测试挂了附最后 15 行输出）；`state.edit_gate_blocks` 计数，满 2 次放行并在 end_reason 标注「未通过自检」。新配置 `verify_edit_gate_enabled`（默认开）、`verify_edit_gate_max_blocks`（默认 2） | 没改、改了没测、测了没过都不能直接收尾 | 假模型单测：无写入被挡；写后没测被挡；测在写之前不算；测试挂被挡且回喂含输出；满 2 次放行；qa 类不挡；开关关闭恢复旧行为；只看本轮（上一轮的写入不算）。全量离线单测不退步 |
| **T2 回归复测** | `ensure_env` 后 `run_eng --repeat 2`，对比 8/12；EVAL-ENG 指标加「门禁挡收尾次数」；写 `doc/records/`；测后 `stop_env` | 量化门禁效果，确认没把通过的题挡坏 | 报告落盘；记录含对比表（题级 / 单次通过率、没改就收尾次数、门禁触发次数、平均步数） |

**风险提示：** 门禁会让部分运行多走几步，可能撞步数上限或 8192 上下文上限（CTX-8K）；T2 会单独看 budget_exceeded 与超长异常有没有上升。

请确认后我再开始编码。

---

## 进度（2026-12-19）

| 步 | 状态 | 测试结果 |
|----|------|----------|
| T0 | ✅ | `tests/test_verify_gate.py` 中 2 项通过：没命中时含 `read_file` 提示与最接近行；空文件不附行号、不崩 |
| T1 | ✅ | 针对性测试 26 passed（新增 `test_verify_gate.py` 13 项 + 旧 `test_verify_task.py` / `test_fs_write.py`）；相关模块 83 passed；全量离线 **760 passed**，13 failed 为已知无关项（12 个需 bge、1 个 `test_version`） |
| T2 | ✅ | 真模型复测 **pass@2 8/12（67%）、单次 13/24（54%，新高）**；门禁挡收尾 8 次（5 次运行，3 次最终通过）；0 次 8192 异常；`budget_exceeded` 2→4；记录 [`../../records/2026-12-19-VERIFY-GATE-T2.md`](../../records/2026-12-19-VERIFY-GATE-T2.md)；测后 stop_env |

实现说明：门禁只在 `task_type=edit` 且状态为 `completed/finished` 时触发；旧计划门禁保持默认关闭。拦截消息沿用节点原有 `[verify_task_failed]` 回喂格式，原因文本注明 edit gate 的具体缺口。
