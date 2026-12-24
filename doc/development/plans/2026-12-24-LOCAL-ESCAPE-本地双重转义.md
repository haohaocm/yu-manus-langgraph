# LOCAL-ESCAPE：本地模型 str_replace 双重转义（2026-12-24）

## 问题是什么

12-23 全本地回归 8/12（12-20 基线 11/12）。单题复现 `cli_add_flag` 抓到的现场：

```text
>> str_replace old='for path in targets:\\n        path.unlink()\\n        print(f"deleted: {path}")'
<< error: old text not found in cleanup.py; call read_file first and copy old verbatim ...;
   closest line 27: '        print(f"deleted: {path}")'
```

- 模型想写多行 `old`，JSON 里应写 `\n`（解析后是真换行），本地 Qwen 写成了 `\\n`，解析后是**反斜杠 + n 两个字符**，文件里自然找不到。
- 提示词已有「不要双重转义」（PROMPT-SLIM 保留在写入块里，edit / general 任务每步都发），但 32B 本地模型时不时仍会犯；这是软约束，挡不住。
- 工具报错只说「找不到 + 最像的一行」，**没点明是转义问题**，模型看不出错在哪：要么换着花样再错（`add_function_with_tests` 12 次 str_replace 全报错、`bugfix_off_by_one` 10/10），要么第一处改成功了就直接收尾（`cli_add_flag`，`--dry-run` 逻辑没写进去，隐藏测试挂）。
- `.py` 的 `write_file` 已有类似兜底（语法错误行里有字面 `\n` 时追加 double-escaped 提示），`str_replace` 的「找不到」分支没有。

## 工作目标

- 本地模型在 `str_replace` 里把换行写成字面 `\n` 时，工具能**自动识别并按真换行再匹配一次**，匹配唯一就直接改成功，结果里标注 `unescaped=true`；修不了时报错**明确指出「你的 old 是双重转义」**，让模型下一步能改对。
- 正常调用（`old` 能直接找到，或本身含真换行）行为完全不变；文件里本来就有字面 `\n`（如 `print("a\nb")`）时，直接匹配命中，不会被误转义。
- 全本地 EVAL-ENG 回到 ≥ 11/12，路由模式不回退。
- **本刀不做**：`write_file` 自动反转义（非 `.py` 文件双转义仍会静默写入字面 `\n`，留待观察）；「改了一处就收尾」的门禁加强；`rename_across_files` 漏改（另一类问题）。

## 步骤

| 步 | 做什么（原逻辑 → 新逻辑） | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** 工具层反转义重试 + 精确报错 ✅ 12-24（9 条单测；已知限制：CRLF 文件下还原后的 `\n` 匹配不上，与所有 str_replace 现状一致，评测题库全为 LF） | **原**：`str_replace_safe` 里 `old` 出现 0 次 → 直接报 `old text not found` + 最像的一行。<br>**新**：出现 0 次时先判断「疑似双重转义」——`old` 里**没有真换行**、但含字面 `\n`（反斜杠 + n）。<br>① 不疑似 → 原样报错（行为不变）。<br>② 疑似且开关开 → 把 `old` 里的 `\n` `\t` `\"` `\\` 按 JSON 规则还原一层得到 `old'`，在文件里再数一次：<br>　- 恰好 1 次（或 `replace_all=true` 且 ≥1 次）→ 用 `old'` 替换；`new` 若同样「无真换行但含字面 `\n`」也还原一层，否则原样用；照常走大小上限、`.py` 语法守卫、备份、写盘；成功结果末尾加 `unescaped=true`。<br>　- 多于 1 次 → 报「找到多处」并说明已按反转义匹配。<br>　- 仍 0 次 → 原报错 + 追加 `hint: old contains a literal backslash-n but no real newline — the JSON argument was probably double-escaped; use a single \n escape`。<br>③ 疑似但开关关 → 不重试，只在报错里追加上面的 hint。<br>开关 `STR_REPLACE_UNESCAPE_ENABLED`（默认 true）。读后改守卫在 tools 节点先过，不受影响。<br>**涉及函数**：`app/tools/fs_write.py` 新增 `_looks_double_escaped`、`_unescape_once`，修改 `str_replace_safe`；`app/config.py` 新增 `str_replace_unescape_enabled`；`.env.example` 补开关。 | 双重转义的 `old` 能一次改成功，修不了时模型看得懂错在哪 | `pytest tests/test_fs_write_unescape.py -q`：① 双转义多行 old 唯一命中 → ok + `unescaped=true`、文件内容正确；② new 同样双转义也被还原；③ 文件里本来含字面 `\n` 时直接命中、不反转义；④ old 含真换行时不触发；⑤ 反转义后仍找不到 → 报错含 double-escaped hint；⑥ 反转义后多处 → 报多处；⑦ 开关关 → 不改文件、报错含 hint；⑧ 还原后 `.py` 语法错误 → 被语法守卫挡、文件不变。离线全量不回退 |
| **T1** 评测指标 ✅ 12-24（2 条单测；离线 1027 通过，15 条 bge 因实验室服务未开失败） | **原**：评测看不到这类修复发生了几次。<br>**新**：`extract_metrics` 新增 `str_replace_unescaped`（数工具结果以 `ok` 开头且含 `unescaped=true` 的条数）；`summarize` 汇总总次数与触发运行数；报告写入守卫行追加「双转义自动修复 N 次（M 次运行触发）」。<br>**涉及函数**：`evals/eng/runner.py` `extract_metrics`；`evals/eng/report.py` `summarize`、`render_markdown`。 | T2 能看到修复实际触发了几次、是否就是挽回的那几题 | 单测：构造含 `unescaped=true` 结果的消息列表，计数正确；报告渲染含该句 |
| **T2** 真模型验收 🟡 12-24 修复生效（全本地 6 次、无副作用），路由 12/12；但全本地仍 8/12，主因是长 `old` 漏抄中间行，另开 STR-REPLACE-DIFF-HINT（[记录](../../records/2026-12-24-LOCAL-ESCAPE-RBE-STALE-T2.md)） | 不改代码。测前 `ensure_env -StartMissing`；全本地（`LLM_PROFILE=local`）12 题 × 2 次；路由 12 题 × 1 次；测后 `stop_env`。对照 12-23：全本地 8/12、路由 12/12。 | 全本地回到 ≥ 11/12；路由不回退；报告里能看到修复次数 | 读两份评测报告：通过率、`str_replace` 报错次数、双转义修复次数、平均步数 |

请确认后我再开始编码（建议 T0、T1 连做，T2 单独点名跑真模型）。
