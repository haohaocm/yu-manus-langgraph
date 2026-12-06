"""
提问整理（QUERY-REWRITE）：把用户说法整理成更清晰的任务文本。

与 ``app.classify``（是否需要 plan）平级；图上应位于 plan_clf 之前。
不负责规划拆解。流水线：normalize → rules →（可选）llm。
"""

from app.rewrite.hybrid import rewrite_query
from app.rewrite.llm_rewrite import rewrite_query_llm
from app.rewrite.normalize import normalize_query
from app.rewrite.result import RewriteConfidence, RewriteResult, RewriteSource
from app.rewrite.rules import rewrite_query_rules

__all__ = [
    "RewriteConfidence",
    "RewriteResult",
    "RewriteSource",
    "normalize_query",
    "rewrite_query",
    "rewrite_query_llm",
    "rewrite_query_rules",
]
