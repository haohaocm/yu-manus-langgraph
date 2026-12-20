"""MULTI-AGENT-ROUTE：多模型分级调用（难度档位表 + 调用统计 + 路由调用器）。"""

from app.routing.difficulty import RULES, DifficultyVerdict, Rule, classify_difficulty
from app.routing.invoker import TierInvoker
from app.routing.stats import CallRecord, CallStatsHandler, summarize_records
from app.routing.tiers import (
    NODE_TIERS,
    TIERS,
    Tier,
    parse_difficulty,
    resolve_node_profile,
    resolve_node_tier,
    tier_to_profile,
)

__all__ = [
    "NODE_TIERS",
    "RULES",
    "TIERS",
    "CallRecord",
    "CallStatsHandler",
    "DifficultyVerdict",
    "Rule",
    "Tier",
    "TierInvoker",
    "classify_difficulty",
    "parse_difficulty",
    "resolve_node_profile",
    "resolve_node_tier",
    "summarize_records",
    "tier_to_profile",
]
