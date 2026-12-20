# EVAL-ENG：工程任务回归集

一条命令让**真模型** Agent 跑一组「改小工程」题，本机自动判分、存档，并和上一次同模式报告对比。用来回答：**改完 prompt / 图 / 工具后，Agent 写代码是变好了还是变坏了，挂在哪。**

计划：[`../development/plans/2026-12-18-EVAL-ENG-工程任务回归集.md`](../development/plans/2026-12-18-EVAL-ENG-工程任务回归集.md) · 基线：[`../records/2026-12-18-EVAL-ENG-基线.md`](../records/2026-12-18-EVAL-ENG-基线.md)

---

## 1. 怎么跑

```powershell
# 真模型前先起环境（Qwen 18000 / bge 18001 隧道）；不需要起 app
powershell -File scripts/ensure_env.ps1 -StartMissing

python -m evals.eng.run_eng --list                         # 列题
python -m evals.eng.run_eng                                # 全部题各 1 次（live）
python -m evals.eng.run_eng --repeat 2                     # 每题 2 次，统计 pass@2
python -m evals.eng.run_eng --cases bugfix_off_by_one,rename_across_files
python -m evals.eng.run_eng --dry-ref                      # 离线：用参考答案验判分器，不启 Agent
python -m evals.eng.run_eng --cases xxx --no-save          # 调试单题，不写报告

pytest tests/test_eval_eng.py -q                           # 判分器自测（离线）
```

- live 模式开跑前会探 `127.0.0.1:18000`，不通直接退出码 2。
- 退出码 = 没通过的题数（0 表示全过）。
- 建议设 `LANGCHAIN_OPENAI_TCP_KEEPALIVE=0`，去掉 langchain-openai 关于代理的告警。
- 全量 `--repeat 2` 约 17 分钟；实验室 SSH 隧道可能被远端断开，长跑时用断线自动重连的写法：
  `while ($true) { ssh ... -N -L 18000:127.0.0.1:8000 -L 18001:127.0.0.1:8001 ...; Start-Sleep 3 }`

## 2. 一次运行发生了什么

1. 把 `tasks/<id>/repo/` 拷到 `artifacts/eval_eng_runs/<id>_xxxx/`（临时工作区，跑完保留，便于事后看 Agent 改了啥）。
2. 设评测环境：`WORKSPACE_ROOT=<工作区>`、`HITL_ENABLED=false`、`CHECKPOINT_ENABLED=false`、`MCP_ENABLED=false`、`WRITE_BACKUP=false`、`LONG_MEM_PREFS_ON_PERSIST_ENABLED=false`、`LONG_MEM_RULES_FASTPATH_ENABLED=false`（后三项防 `.ca1.bak` / `preferences.md` 被算成 Agent 改动），并清配置/单例缓存。
3. 直接调 `run_manus(题面 + 评测说明, max_steps=题目上限)`；不走 HTTP。
4. 判分（**不信 Agent 自述**）：
   - 先对比原仓库算出改动文件；
   - 再依次查：禁改文件、旧名残留、必需文件、文件含字、答案关键词、Agent 自写测试、变体（mutant）击杀、隐藏测试。
   - 隐藏测试在跑完后才拷进 `_eval_hidden/`，Agent 看不到。

## 3. 怎么加一道题

在 `evals/eng/tasks/<id>/` 下建：

| 路径 | 作用 |
|------|------|
| `task.json` | 题面与判分配置（字段见下） |
| `repo/` | 初始小仓库，**必须带 `pytest.ini`**（`[pytest]` + `pythonpath = .`），隔离主仓配置 |
| `hidden_tests/` | 隐藏验收测试（可空；问答题可不建） |
| `reference/` | 参考答案文件，覆盖到 repo 上应能全过 |
| `mutants/` | 仅写测试题：埋 bug 的变体，文件会轮流覆盖 `mutant_check.target` |

`task.json` 字段：

| 字段 | 说明 |
|------|------|
| `id` / `title` / `difficulty`（easy/medium/hard）/ `category` | 基本信息；`id` 必须等于目录名 |
| `prompt` | 给 Agent 的题面（runner 会追加「工作区根就是项目根、可跑 pytest、完成后 terminate」） |
| `max_steps` | 步数上限，默认 20 |
| `forbidden_changes` | 不准改的文件；`["*"]` 表示整个仓库都不准动（问答题） |
| `forbidden_patterns` | `[{glob, pattern}]`，改完后不得再出现的正则（如旧函数名） |
| `required_files` | 必须存在的文件 |
| `file_contains` | `[{path, text}]`，文件里必须包含的字 |
| `answer_keywords` | 答复里必须出现的关键词（问答题） |
| `agent_tests` | Agent 自写的测试文件，必须能在其改后的仓库上通过 |
| `mutant_check` | `{target, min_killed}`：Agent 测试在至少 `min_killed` 个变体上失败才算有效 |
| `reference_answer` | `--dry-ref` 时当作答复 |

加完题后跑 `pytest tests/test_eval_eng.py -q`：参数化用例会自动验「参考答案能过、原样不改会挂」，两条都满足才说明这题判分可信。

## 4. 怎么读报告

报告在 `artifacts/eval_eng/<时间戳>_<模式>.json` 和同名 `.md`。

| 指标 | 含义 |
|------|------|
| 题级通过（pass@k） | k 次里至少过一次的题数 / 总题数；看「能力上限」 |
| 单次通过 | 通过次数 / 总运行次数；看「稳定性」 |
| 平均步数 / 平均工具调用 | 只统计 live；越少越省 |
| tool call 泄漏成正文的运行数 | 模型把 `<tool_call>` 写进正文、最终也没被解析成结构化调用的运行数；>0 说明兜底没接住 |
| 输出被长度截断的运行数 | 有 AI 消息 `finish_reason=length` 的运行数 |
| 触发 tool call 兜底的运行数 | 漏出的 `<tool_call>` 被宽容解析或回喂重试过的运行数（`fallback_parsed` / `fallback_retries`） |
| 失败归类 | 见下 |
| 与上一份对比 | 同模式上一份报告：通过率变化、平均步数变化、**由过变挂**（回归）、由挂变过 |

失败归类（按优先级取第一个）：

| 归类 | 含义 |
|------|------|
| `infra_error` | 连不上模型（隧道断等），不算 Agent 能力；出现后会重探模型，不通则中止，报告存 `aborted/` 不参与对比 |
| `exception` | 跑 Agent 时抛其它异常 |
| `forbidden_change` | 改了禁改文件（如测试文件、问答题动了代码） |
| `budget_exceeded` | 步数用完 |
| `not_terminated` | 没正常结束（abandoned / cancelled / error 等） |
| `tests_failed` | 其它：隐藏测试挂、旧名残留、变体没杀够、关键词缺失 |

JSON 里每次运行的 `grade.checks` 给出每项检查的通过与细节，`workdir` 指向保留下来的工作区。
