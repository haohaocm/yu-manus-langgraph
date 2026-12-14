"""「记住规则」开跑触发：轻量启发式（不调用 LLM）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 显式「记住 / remember」类意图
_REMEMBER_RE = re.compile(
    r"(请?记住|记下来|记一下|长期记住|存成规则|写入规则|"
    r"remember(?:\s+this|\s+that)?|please\s+remember|save\s+(?:this\s+)?(?:as\s+)?(?:a\s+)?rule|"
    r"always\s+remember)",
    re.IGNORECASE,
)

# 更像「还要做别的活」的信号（命中则默认不早退，除非 LLM 判定 only_remember）
# 注意：勿单独匹配「测试」二字，以免「请记住：测试必须…」被误判为还有别的任务
_OTHER_TASK_RE = re.compile(
    r"(并且|然后|同时|再去|再帮|"
    r"改(一?下|代码|文件)|写(一?个|文件|代码)|运行|跑(一?下)?测试|"
    r"fix|grep|搜索|实现|创建|删除|refactor|implement|run\s+|pytest|"
    r"and\s+then|also\s+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RememberRulesIntent:
    """开跑触发结果：是否像「要记规则」、以及启发式是否倾向仅记规则。"""

    matched: bool
    only_remember_heuristic: bool
    reason: str


def match_remember_rules_intent(text: str) -> RememberRulesIntent:
    """
    判断用户话是否触发「长期规则写入」快路径。

    只做正则/关键词；真正条文由 LLM 抽取（见 ``rules_extract``）。
    """
    raw = (text or "").strip()
    if not raw:
        return RememberRulesIntent(False, False, "empty")
    if not _REMEMBER_RE.search(raw):
        return RememberRulesIntent(False, False, "no_remember_keyword")
    only = not bool(_OTHER_TASK_RE.search(raw))
    return RememberRulesIntent(
        matched=True,
        only_remember_heuristic=only,
        reason="remember_keyword",
    )
