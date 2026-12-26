# STR-REPLACE-DIFF-HINT：str_replace 找不到时指出断点（2026-12-24）

## 问题是什么

12-24 全本地 8/12（双转义修复已生效）。单题复现 `bugfix_off_by_one`：模型的 `old` 跨 10 多行，**中间漏抄了一行中文 docstring**（`page_count` 下的 `"""总条数 …"""`），工具报：

```text
error: old text not found in pager.py; call read_file first and copy old verbatim ...; closest line 6: 'def page_count(...)'
```

`_closest_line` 只拿 `old` 的**首行**找最像的行——首行本来就对，错的是中间。模型看不出断在哪，原样重试到步数用尽（[验收记录](../../records/2026-12-24-LOCAL-ESCAPE-RBE-STALE-T2.md)）。

## 工作目标

- `str_replace` 找不到 `old` 时，报错能**指出从哪一行开始对不上、是哪种错**，并给出文件里那一行的原文，例如：
  - 漏行：`old line 3 skips file line 8: '    """总条数 …"""'`
  - 内容不同：`old line 3 differs from file line 8: old '…' vs file '…'`
  - 只是缩进不同：`old line 3 has different indentation from file line 8: '…'`
  - 多出一行：`old line 3 is not in the file (file line 8 is '…')`
  - 超出文件末尾：`old line 3+ runs past end of file`
  
  同时附「把 `old` 缩到改动处附近 3～5 行唯一片段」的建议。模型下一步可以补上漏行或改用短片段。
- 只改**报错文案**，匹配规则不变：能找到的调用、成功结果、双转义修复、读后改守卫全部不受影响。
- 全本地 EVAL-ENG ≥ 11/12，路由模式 12/12 不回退。
- **本刀不做**：模糊匹配 / 自动纠正 `old` 后直接替换（风险大，可能改错地方）；CRLF 文件；`write_file` 侧的改动。

## 步骤

| 步 | 做什么（原逻辑 → 新逻辑） | 工作目标 | 如何测试 |
|---|---|---|---|
| **T0** 逐行断点定位 + 报错文案 ✅ 12-24（12 条单测；锚点额外允许「文件行以 old 首行结尾」、末行允许是文件行前缀，贴合子串匹配；离线 1052 通过，15 条 bge 因实验室服务未开失败） | **原**：`old` 出现 0 次 → 报 `old text not found` + `_closest_line` 给的「与首行最像的一行」（+ 疑似双转义时的 hint）。<br>**新**：出现 0 次且开关开时，先做逐行断点定位（疑似双转义时用反转义后的 `old` 来比，否则用原 `old`）：<br>① **找锚点**：取 `old` 首个非空行，去首尾空白后在文件里找**完全相等**的行；可能有多处，每处都试着往下比，取「连续对上行数最多」的那处。<br>② 一处锚点都没有 → 退回现有「closest line」提示（行为同今天）。<br>③ 有锚点 → 从锚点起 `old` 与文件**逐行**比（先比原文，原文相等就继续）：遇到第一处不等时按顺序判断——<br>　- 去空白后相等 → **缩进不同**；<br>　- `old` 这一行等于文件往后 1～3 行中的某行 → **漏了文件第 M（～M+k）行**，给出漏掉的原文；<br>　- `old` 下一行等于文件这一行 → **`old` 多了一行**；<br>　- 文件已到末尾 → **超出文件末尾**；<br>　- 其余 → **内容不同**，同时给 `old` 行和文件行原文（各截 200 字符）。<br>　若 `old` 每行都对上却仍整体不匹配（多为末尾空白/换行差异）→ 报「逐行一致但整体不一致，检查行尾空白」。<br>④ 有断点结论时**替换**原 closest line 那句，并追加缩短建议；双转义 hint 照旧追加。<br>开关 `STR_REPLACE_DIFF_HINT_ENABLED`（默认 true；关掉 = 今天的行为）。<br>**涉及函数**：`app/tools/fs_write.py` 新增 `_diff_hint(old, text) -> str \| None`（内部 `_find_anchors`、`_walk_from`），修改 `str_replace_safe` 的 `count == 0` 分支；`app/config.py` 新增 `str_replace_diff_hint_enabled`；`.env.example` 补开关。 | 模型拿到「第几行断、断成什么样、文件里原文是什么」，下一步能改对 | `pytest tests/test_str_replace_diff_hint.py -q`：① 漏中间一行（复刻 pager.py 中文 docstring）→ 报错含 `skips file line` + 那行原文；② 连续漏 2 行 → 报行号区间；③ 改了一个字 → `differs` + 两边原文；④ 只差缩进 → `indentation`；⑤ 多一行 → `not in the file`；⑥ 超出末尾 → `past end of file`；⑦ 首行在文件里不存在 → 退回 `closest line`；⑧ 首行有多处 → 选对上最多的那处；⑨ 双转义且反转义后仍漏行 → 同时含断点提示与 double-escaped hint；⑩ 开关关 → 报错与今天一致；⑪ 能找到时行为不变、文件正确修改。离线全量不回退 |
| **T1** 评测指标 ✅ 12-24（2 条单测） | **原**：报告只看得到 `str_replace` 报错总数，看不出断点提示有没有用。<br>**新**：`extract_metrics` 新增 `str_replace_diff_hints`（`str_replace` 报错里含断点提示的条数）和 `str_replace_hint_recovered`（断点提示之后、同一文件的下一次 `str_replace` 成功的次数）；`summarize` 汇总；报告写入守卫行追加「断点提示 N 次，其后改成功 K 次」。<br>**涉及函数**：`evals/eng/runner.py` `extract_metrics`；`evals/eng/report.py` `summarize`、`render_markdown`。 | T2 能看出提示触发了几次、触发后模型有没有改对 | 单测：构造「提示报错 → 同文件 ok」与「提示报错 → 别的文件 ok」两段消息，前者计 1 次挽回、后者不计；报告渲染含该句 |
| **T2** 真模型验收 ✅ 12-24 全本地 pass@2 **11/12**（单次 16/24，+3 题：`bugfix_off_by_one`、`cli_add_flag`、`config_and_code`；断点提示 15 次、其后改成功 4 次），路由 **12/12**（平均 7.2 步），达标收口（[验收记录](../../records/2026-12-24-STR-REPLACE-DIFF-HINT-T2.md)） | 不改代码。测前 `ensure_env -StartMissing`；全本地（`LLM_PROFILE=local`、`LLM_ROUTING_ENABLED=false`）12 题 × 2 次；路由 12 题 × 1 次；`PROMPT_SLIM_ENABLED=true`；测后 `stop_env`。对照 12-24：全本地 8/12（单次 13/24）、路由 12/12。 | 全本地 ≥ 11/12；路由不回退；`bugfix_off_by_one`、`add_function_with_tests` 的 `str_replace` 报错次数明显下降 | 读两份评测报告：通过率、`str_replace` 报错次数、断点提示次数与挽回次数、平均步数；结论写入 `doc/records/` |

请确认后我再开始编码（建议 T0、T1 连做，T2 单独点名跑真模型）。
