"""证据可信度（CRED）：命中规则打分 + 工具结果统一评估入口。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Sequence

from langchain_core.messages import BaseMessage, ToolMessage

CredLevel = Literal["high", "medium", "low"]
ToolCredPolicy = Literal["trust", "score_retrieval", "skip"]

# 工具分策（对内）；对外只走 evaluate_tool_evidence
_TOOL_CRED_POLICY: dict[str, ToolCredPolicy] = {
    "semantic_search": "score_retrieval",
    "read_file": "trust",
    "write_file": "trust",
    "str_replace": "trust",
    "run_shell": "trust",
    "terminate": "trust",
    "explore_codebase": "skip",
    "grep": "trust",
    "list_dir": "trust",
}

_SEMANTIC_HIT_LINE = re.compile(
    r"^\s*(?P<idx>\d+)\.\s+score=(?P<score>[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s+"
    r".*?\bpath=(?P<path>.+):(?P<start>\d+)-(?P<end>\d+)\s*$"
)

@dataclass(frozen=True)
class ScoredHit:
    """单条检索证据的可信度结果。"""

    path: str
    score: float
    cred: CredLevel
    reason: str
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为普通 dict，便于写入 Tool 文本或 state。"""
        return {
            "path": self.path,
            "score": self.score,
            "cred": self.cred,
            "reason": self.reason,
            "source": self.source,
        }


def _as_float(value: Any, default: float = 0.0) -> float:
    """把命中分数字段安全转成 float。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_hit(hit: Mapping[str, Any] | Any) -> tuple[str, float, str]:
    """
    从 HybridHit / dict 抽出 path、相关度 score、可选 source。

    支持属性或 mapping；缺省为空路径、0 分、空来源。
    """
    if isinstance(hit, Mapping):
        path = str(hit.get("path") or "").strip()
        score = _as_float(hit.get("score"), 0.0)
        source = str(hit.get("source") or hit.get("origin") or "").strip()
        return path, score, source
    path = str(getattr(hit, "path", "") or "").strip()
    score = _as_float(getattr(hit, "score", 0.0), 0.0)
    source = str(
        getattr(hit, "source", None) or getattr(hit, "origin", None) or ""
    ).strip()
    return path, score, source


def _looks_like_workspace_path(path: str) -> bool:
    """粗判是否像仓库内相对路径（非 URL、非空）。"""
    p = (path or "").strip()
    if not p:
        return False
    lower = p.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return False
    if "://" in p:
        return False
    return True


def score_retrieval_hit(
    hit: Mapping[str, Any] | Any,
    *,
    high_score_threshold: float = 0.55,
    low_score_threshold: float = 0.15,
    source_allowlist: Sequence[str] | None = None,
    source_blocklist: Sequence[str] | None = None,
) -> ScoredHit:
    """
    对单条检索命中做规则可信度分层（不调 LLM）。

    优先级：来源黑名单 → 来源白名单 → 极低相关度 → 工作区路径且高相关 → 默认 medium。
    升 ``high`` 条件偏严，缺信号时宁 ``medium``，避免迷信坏证据。
    """
    path, score, source = _normalize_hit(hit)
    allow = {str(x).strip().lower() for x in (source_allowlist or []) if str(x).strip()}
    block = {str(x).strip().lower() for x in (source_blocklist or []) if str(x).strip()}
    src_key = source.lower()

    if src_key and src_key in block:
        return ScoredHit(
            path=path,
            score=score,
            cred="low",
            reason="source_blocklist",
            source=source,
        )

    if src_key and src_key in allow:
        return ScoredHit(
            path=path,
            score=score,
            cred="high",
            reason="source_allowlist",
            source=source,
        )

    if score < float(low_score_threshold):
        return ScoredHit(
            path=path,
            score=score,
            cred="low",
            reason="low_relevance",
            source=source,
        )

    if not path and not source:
        return ScoredHit(
            path=path,
            score=score,
            cred="low",
            reason="unknown_source",
            source=source,
        )

    if _looks_like_workspace_path(path) and score >= float(high_score_threshold):
        return ScoredHit(
            path=path,
            score=score,
            cred="high",
            reason="workspace_high_relevance",
            source=source,
        )

    return ScoredHit(
        path=path,
        score=score,
        cred="medium",
        reason="default_medium",
        source=source,
    )


def score_retrieval_hits(
    hits: Sequence[Mapping[str, Any] | Any] | None,
    *,
    high_score_threshold: float = 0.55,
    low_score_threshold: float = 0.15,
    source_allowlist: Sequence[str] | None = None,
    source_blocklist: Sequence[str] | None = None,
) -> list[ScoredHit]:
    """
    批量给检索命中打 CRED；空列表返回 []。

    入参可为 ``HybridHit`` 或含 path/score/source 的 dict。
    """
    out: list[ScoredHit] = []
    for hit in hits or []:
        out.append(
            score_retrieval_hit(
                hit,
                high_score_threshold=high_score_threshold,
                low_score_threshold=low_score_threshold,
                source_allowlist=source_allowlist,
                source_blocklist=source_blocklist,
            )
        )
    return out


def format_cred_tag(scored: ScoredHit) -> str:
    """生成短标注，供 Tool 文本或近窗降权展示（如 ``[cred=low]``）。"""
    return f"[cred={scored.cred}]"


def tool_cred_policy(tool_name: str) -> ToolCredPolicy:
    """查询工具 CRED 策略；未知工具默认 skip，避免误伤。"""
    name = (tool_name or "").strip()
    return _TOOL_CRED_POLICY.get(name, "skip")


def parse_semantic_search_hits(content: str) -> list[dict[str, Any]]:
    """
    从 ``semantic_search`` 可读文本解析命中行。

    解析失败的行跳过；无命中返回 []。
    """
    hits: list[dict[str, Any]] = []
    for line in str(content or "").splitlines():
        m = _SEMANTIC_HIT_LINE.match(line)
        if not m:
            continue
        hits.append(
            {
                "path": str(m.group("path") or "").strip(),
                "score": _as_float(m.group("score"), 0.0),
                "source": "",
            }
        )
    return hits


@dataclass
class CredApplyResult:
    """统一评估入口的返回：可能改写后的正文 + 策略 + 命中分。"""

    content: str
    policy: ToolCredPolicy
    scored: list[ScoredHit] = field(default_factory=list)
    changed: bool = False

    def scored_dicts(self) -> list[dict[str, Any]]:
        """命中分序列化列表。"""
        return [s.to_dict() for s in self.scored]


def _split_csv(raw: str | None) -> list[str]:
    """逗号分隔配置转列表。"""
    if not raw:
        return []
    return [p.strip() for p in str(raw).split(",") if p.strip()]


def _annotate_semantic_search_content(
    content: str,
    scored: Sequence[ScoredHit],
) -> str:
    """把 cred 标签嵌进 semantic_search 命中行（按解析顺序对齐）。"""
    if not scored:
        return content
    lines = str(content or "").splitlines()
    out: list[str] = []
    si = 0
    for line in lines:
        m = _SEMANTIC_HIT_LINE.match(line)
        if m and si < len(scored):
            tag = format_cred_tag(scored[si])
            # 避免重复标注
            if "[cred=" not in line:
                line = f"{tag} {line}"
            si += 1
        out.append(line)
    summary = ",".join(f"{s.cred}" for s in scored)
    if summary and not any(x.startswith("cred_summary=") for x in out):
        out.insert(1 if out else 0, f"cred_summary={summary}")
    return "\n".join(out)


def evaluate_tool_evidence(
    tool_name: str,
    content: str,
    *,
    enabled: bool = True,
    high_score_threshold: float = 0.55,
    low_score_threshold: float = 0.15,
    source_allowlist: Sequence[str] | None = None,
    source_blocklist: Sequence[str] | None = None,
) -> CredApplyResult:
    """
    工具结果统一 CRED 评估入口（任意工具可走；内部分策）。

    - trust / skip：正文不变
    - score_retrieval：解析命中 → C1 打分 → 正文嵌入 ``[cred=…]``
    """
    text = str(content or "")
    policy = tool_cred_policy(tool_name)
    if not enabled or policy in ("trust", "skip"):
        return CredApplyResult(content=text, policy=policy, scored=[], changed=False)

    if policy == "score_retrieval":
        hits = parse_semantic_search_hits(text)
        if not hits:
            return CredApplyResult(
                content=text,
                policy=policy,
                scored=[],
                changed=False,
            )
        scored = score_retrieval_hits(
            hits,
            high_score_threshold=high_score_threshold,
            low_score_threshold=low_score_threshold,
            source_allowlist=source_allowlist,
            source_blocklist=source_blocklist,
        )
        new_text = _annotate_semantic_search_content(text, scored)
        return CredApplyResult(
            content=new_text,
            policy=policy,
            scored=scored,
            changed=new_text != text,
        )

    return CredApplyResult(content=text, policy=policy, scored=[], changed=False)


def evaluate_tool_evidence_from_settings(
    tool_name: str,
    content: str,
    settings: Any | None = None,
) -> CredApplyResult:
    """从 Settings 读开关与阈值后调用 ``evaluate_tool_evidence``。"""
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    enabled = bool(getattr(settings, "cred_score_enabled", True))
    return evaluate_tool_evidence(
        tool_name,
        content,
        enabled=enabled,
        high_score_threshold=float(
            getattr(settings, "cred_high_score_threshold", 0.55)
        ),
        low_score_threshold=float(
            getattr(settings, "cred_low_score_threshold", 0.15)
        ),
        source_allowlist=_split_csv(
            getattr(settings, "cred_source_allowlist", "") or ""
        ),
        source_blocklist=_split_csv(
            getattr(settings, "cred_source_blocklist", "") or ""
        ),
    )


def apply_cred_to_tool_messages(
    messages: Sequence[BaseMessage] | None,
    *,
    settings: Any | None = None,
) -> tuple[list[BaseMessage], list[dict[str, Any]]]:
    """
    对本轮消息中的 ToolMessage 统一跑 CRED；返回新列表与 scored 旁路。

    非 ToolMessage 原样保留；trust/skip 工具不改写。
    """
    src = list(messages or [])
    out: list[BaseMessage] = []
    all_scored: list[dict[str, Any]] = []
    for msg in src:
        if not isinstance(msg, ToolMessage):
            out.append(msg)
            continue
        name = str(getattr(msg, "name", "") or "")
        applied = evaluate_tool_evidence_from_settings(
            name,
            str(msg.content or ""),
            settings=settings,
        )
        if applied.scored:
            all_scored.extend(
                {
                    **d,
                    "tool": name,
                }
                for d in applied.scored_dicts()
            )
        if applied.changed:
            out.append(
                ToolMessage(
                    content=applied.content,
                    tool_call_id=str(getattr(msg, "tool_call_id", "") or ""),
                    name=name or None,
                )
            )
        else:
            out.append(msg)
    return out, all_scored


def format_cred_usage_hint(messages: Sequence[BaseMessage] | None) -> str:
    """
    C3 极薄：若近窗已有 ``[cred=`` 标记，返回一句用法说明；否则空串。

    供 reason 拼进 next_prompt，不在 reason 内维护分策。
    """
    blob = ""
    for m in messages or []:
        blob += str(getattr(m, "content", "") or "")
        if len(blob) > 8000:
            break
    if "[cred=" not in blob:
        return ""
    return (
        "[cred_usage] Treat [cred=high] as stronger evidence; "
        "[cred=low] as weak hints only—do not decide solely on low-cred hits; "
        "prefer cross-check or another search when unsure."
    )
