# GATE-TRIGGER：修门禁触发（让改码任务都被收尾检查覆盖）

## 工作目标

- 改码任务收尾前都会经过 VERIFY-GATE（有没有成功写入、写入后测试是否通过），不再因为任务类型分错而漏检。
- 现状（规则分类器离线实测 12 道评测题）：11 道改码题只有 4 道判成 `edit`；6 道落到 `general`（「新增 / 增加 / 重命名 / 给它增加」等常见说法不在关键词表里），`feature_across_modules` 因题面含「用法」被判成 `explore`（只读探索，会拦写文件工具）。门禁条件是 `task_type == "edit"`，分类一错就整个失效。
- 本刀边界：不改门禁的检查标准（STEP-STOP T0 已调过），验证仍是规则；不改 DIFF-CLF 难度判档。任务类型分类改为「规则先判、拿不准再问本地小模型」的混合方式（用户 2026-12-22 确认）。

## 步骤表

| 步骤 | 做什么 | 工作目标 | 如何测试 | 状态 |
|---|---|---|---|---|
| T0 | **任务类型改为混合分类**：原来是纯关键词规则，只有一张「强改码词」表，命中才算 `edit`，没命中且含「搜索 / 用法」就判 `explore`，否则落 `general`，每次判定都当作确定结论。改为「规则先判、拿不准再问本地小模型」：① 规则给每个结论标置信度——寒暄、明确的只读声明（「只读」「不要修改任何文件」；「不要修改方法签名」不算）、强改码词、纯讲解句为**高置信**，直接定案、不调模型；只命中新增的「一般改码动作词」（新增、增加、重命名、修改、实现、删除、替换等）、改码词与讲解词同时出现、或什么信号都没有时为**低置信**；② 低置信时调本地小模型（节点档位固定 low）读题判类型，输出 JSON；③ 模型报错 / 输出坏掉 / 没有模型时回退规则结论（规则本身也补上一般改码动作词，回退后 11 道改码题同样判 `edit`）；④ 防误拦：模型判成只读类（`qa` / `explore`）但自评置信度低，或规则已看到强改码词时，改按 `general` 处理（工具全开），宁可多开工具也不把改码任务拦死；⑤ 新开关 `TASK_CLF_MODE`（`hybrid` 默认 / `rules` / `llm`），单测默认 `rules`，避免假模型被分类多耗一条回复。涉及：`app/reason_task/clf.py` 的 `classify_task_type`（规则 + 置信度）、新增 `app/reason_task/llm_clf.py`（`classify_task_type_llm`、`classify_task_type_hybrid`）、`app/reason_task/types.py` 的 `TaskTypeVerdict`（加 `confidence`）、`app/graph/nodes.py` 的 `make_task_clf_node`、`app/graph/build.py` 的低档模型工厂、`app/routing/tiers.py` 的 `NODE_TIERS`、`app/config.py`、`tests/conftest.py` | 改码意图靠模型理解、明确的题不多花时间；分类出错时不把改码任务拦死 | 新增 `tests/test_gate_trigger.py`：12 道评测题规则模式逐题断言（11 道 `edit`、`locate_and_explain` 非 `edit`）；高置信题不调模型；低置信题调假模型并采用其结论；模型输出坏掉 / 报错回退规则；模型判只读但低置信 → `general`；「不要修改方法签名」不算只读声明；`rules` 模式从不调模型；全量离线单测不回退 | ✅ 2026-12-22 |
| T1 | **门禁兜底触发条件**：原来 VERIFY-GATE 只在 `task_type == "edit"` 时检查；改为「任务类型是 `edit`」**或**「本轮有过成功写入（`write_file` / `str_replace` 返回 ok）」任一成立就检查。这样即使分类仍然判错，只要 Agent 真的改了文件，收尾前也会被检查；纯问答、没写文件的任务照旧不检查。涉及：`app/graph/nodes.py` 的 `make_verify_task_node`（门禁条件处，复用 `app/evaluation/completion_judge.py` 的 `changed_paths` 判断本轮写入） | 门禁不再依赖分类正确 | `tests/test_gate_trigger.py` 补测：`general` 类任务写了文件、工作区有测试但没跑 → 被挡回；`general` 类任务没写文件 → 不检查直接放行；`edit` 类原行为不变；`pytest tests/test_verify_gate.py tests/test_step_stop_rules.py` 与全量离线单测不回退 | ✅ 2026-12-22 |
| T2 | **真模型回归**（可选，点名再做）：路由模式跑 12 题 × 1 次，对比今天 ROUTE-MIX 组合 A 的结果，看门禁触发次数、通过率、平均步数。测前 `ensure_env`，测后 `stop_env` | 确认门禁覆盖变广后没有把能通过的题挡坏 | `python -m evals.eng.run_eng --route`；报告中「VERIFY-GATE 挡收尾」次数与通过率；预计花费约 ¥0.6 | ✅ 2026-12-23（复用 12-22 晚 PROMPT-SLIM T1 回归 `20261222_210450_683001`：12/12、平均步数 7.0；门禁挡回 2 次——`edge_case_empty`（原判 general）、`feature_across_modules`（原判 explore），均补齐后通过；通过率与步数同时受 PROMPT-SLIM 影响，门禁覆盖结论不受影响） |

GATE-TRIGGER 全部完成。
