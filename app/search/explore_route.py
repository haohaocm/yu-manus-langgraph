"""
Explore 路由：判断目标更适合小范围直接检索，还是大规模 Explore。

- rules（默认）：仅规则，不调 LLM
- llm：短调用 LLM 二分类
- hybrid：规则高置信定案；低置信再调 LLM（失败回退规则）
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.config import Settings, get_settings

SearchRouteKind = Literal["small", "explore"]
SearchRouteConfidence = Literal["high", "low"]

# ---------------------------------------------------------------------------
# 小范围：路径/文件/符号已清楚，一次检索或点名阅读即可
# ---------------------------------------------------------------------------

_FILE_PATH_RE = re.compile(
    r"("
    r"[A-Za-z]:\\|"
    r"/[\w./\-]+|"
    r"[\w.\-]+\.(py|md|txt|json|yml|yaml|java|ts|tsx|js|go|rs|toml)"
    r")",
    re.IGNORECASE,
)

_SYMBOL_RE = re.compile(
    r"("
    r"`[^`]+`|"
    r"\b[A-Z][a-zA-Z0-9]+(?:Service|Controller|Node|Tool|Manager)\b|"
    r"\b[a-z_][a-z0-9_]{2,}\("
    r")"
)

_SMALL_HINT_RE = re.compile(
    "|".join(
        [
            r"这个文件",
            r"该文件",
            r"打开",
            r"读一下",
            r"看一下这[个份]",
            r"top_?k",
            r"\bread_file\b",
            r"\bsemantic_search\b",
        ]
    ),
    re.IGNORECASE,
)

_EXPLORE_STRONG_RE = re.compile(
    "|".join(
        [
            r"全项目",
            r"整个项目",
            r"整个仓库",
            r"全仓",
            r"代码库",
            r"codebase",
            r"梳理",
            r"摸清",
            r"理清",
            r"找出所有",
            r"所有调用",
            r"所有引用",
            r"到处",
            r"分布在哪",
            r"怎么串",
            r"如何串起来",
            r"端到端",
            r"整条链路",
            r"架构",
            r"explore",
            r"广泛搜索",
            r"大范围",
        ]
    ),
    re.IGNORECASE,
)

_EXPLORE_SOFT_RE = re.compile(
    "|".join(
        [
            r"哪里在用",
            r"哪儿用到",
            r"有哪些地方",
            r"相关的文件",
            r"相关代码",
            r"整个.+模块",
            r"模块里.+怎么",
            r"流程是怎样",
            r"数据流",
            r"调用链",
            r"依赖关系",
            r"扫一遍",
            r"搜索一下仓库",
            r"在仓库里找",
        ]
    ),
    re.IGNORECASE,
)

_ROUTE_LLM_SYSTEM = """You classify whether a codebase question needs broad Explore vs small direct search.
Reply with ONLY a JSON object, no markdown:
{"kind": "small" or "explore", "reason": "short English or Chinese"}
kind=explore: whole repo/module, call chains, find all usages, architecture梳理, multi-hop.
kind=small: known file/path/symbol, single topical semantic_search, narrow fact.
"""


@dataclass(frozen=True)
class SearchRouteVerdict:
    """一次大/小检索路由结论。"""

    kind: SearchRouteKind
    reason: str
    signals: tuple[str, ...] = ()
    confidence: SearchRouteConfidence = "high"
    source: str = "rules"

    def to_dict(self) -> dict:
        """序列化，便于日志与测试。"""
        return {
            "kind": self.kind,
            "reason": self.reason,
            "signals": list(self.signals),
            "confidence": self.confidence,
            "source": self.source,
        }


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """从模型输出中取出第一个 JSON 对象。"""
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def route_search_rules(goal: str) -> SearchRouteVerdict:
    """
    仅用规则判定 small / explore，并给出置信度。

    高置信：强 explore 信号，或明确路径/符号锚点。
    低置信：仅软 explore、或无信号默认 small（交给 hybrid 时可调 LLM）。
    """
    text = (goal or "").strip()
    if not text:
        return SearchRouteVerdict(
            kind="small",
            reason="empty_goal_default_small",
            signals=("empty",),
            confidence="high",
            source="rules",
        )

    signals: list[str] = []
    has_path = bool(_FILE_PATH_RE.search(text))
    has_symbol = bool(_SYMBOL_RE.search(text))
    small_hint = bool(_SMALL_HINT_RE.search(text))
    strong = bool(_EXPLORE_STRONG_RE.search(text))
    soft = bool(_EXPLORE_SOFT_RE.search(text))

    if has_path:
        signals.append("file_path")
    if has_symbol:
        signals.append("symbol")
    if small_hint:
        signals.append("small_hint")
    if strong:
        signals.append("explore_strong")
    if soft:
        signals.append("explore_soft")

    if strong:
        return SearchRouteVerdict(
            kind="explore",
            reason="explore_strong_signal",
            signals=tuple(signals),
            confidence="high",
            source="rules",
        )

    if (has_path or has_symbol or small_hint) and not soft:
        return SearchRouteVerdict(
            kind="small",
            reason="anchored_small_scope",
            signals=tuple(signals) or ("anchor",),
            confidence="high",
            source="rules",
        )

    if soft:
        return SearchRouteVerdict(
            kind="explore",
            reason="explore_soft_signal",
            signals=tuple(signals),
            confidence="low",
            source="rules",
        )

    return SearchRouteVerdict(
        kind="small",
        reason="default_small",
        signals=tuple(signals) or ("default",),
        confidence="low",
        source="rules",
    )


def route_search_llm(goal: str, model: BaseChatModel) -> SearchRouteVerdict:
    """
    短调 LLM 判定 small / explore；解析失败则回退 ``route_search_rules``。
    """
    text = (goal or "").strip()
    if not text:
        return route_search_rules(text)

    try:
        ai = model.invoke(
            [
                SystemMessage(content=_ROUTE_LLM_SYSTEM),
                HumanMessage(content=f"Goal:\n{text}"),
            ]
        )
        content = getattr(ai, "content", None)
        if not isinstance(content, str):
            content = str(content or "")
        obj = _extract_json_object(content)
        if obj is None or "kind" not in obj:
            fb = route_search_rules(text)
            return SearchRouteVerdict(
                kind=fb.kind,
                reason=f"llm_parse_fail_fallback:{fb.reason}",
                signals=fb.signals + ("llm_parse_fail",),
                confidence=fb.confidence,
                source="rules",
            )
        kind_raw = str(obj.get("kind") or "").strip().lower()
        kind: SearchRouteKind = "explore" if kind_raw == "explore" else "small"
        reason = str(obj.get("reason") or "llm_route").strip()[:200]
        return SearchRouteVerdict(
            kind=kind,
            reason=reason or "llm_route",
            signals=("llm",),
            confidence="high",
            source="llm",
        )
    except Exception as exc:  # noqa: BLE001
        fb = route_search_rules(text)
        err = str(exc).replace("\n", " ")[:80]
        return SearchRouteVerdict(
            kind=fb.kind,
            reason=f"llm_error_fallback:{fb.reason}:{err}",
            signals=fb.signals + ("llm_error",),
            confidence=fb.confidence,
            source="rules",
        )


def route_search(
    goal: str,
    *,
    model: BaseChatModel | None = None,
    settings: Settings | None = None,
    mode: str | None = None,
) -> SearchRouteVerdict:
    """
    按 ``SEARCH_ROUTE_MODE``（或显式 mode）分流：rules / llm / hybrid。

    默认 rules：不调 LLM。hybrid：规则高置信直接定案，否则 LLM。
    """
    s = settings or get_settings()
    m = (mode or getattr(s, "search_route_mode", None) or "rules").strip().lower()
    text = goal or ""

    if m == "llm":
        if model is None:
            return route_search_rules(text)
        return route_search_llm(text, model)

    if m == "hybrid":
        rules_v = route_search_rules(text)
        if rules_v.confidence == "high":
            return rules_v
        if model is None:
            return rules_v
        return route_search_llm(text, model)

    # rules（默认）及未知 mode
    return route_search_rules(text)
