"""难度档位表：任务难度（low / mid / high）→ 模型档案，以及图节点 → 档位的固定规则。"""

from __future__ import annotations

from typing import Literal

from app.config import Settings, get_settings

Tier = Literal["low", "mid", "high"]
TIERS: tuple[Tier, ...] = ("low", "mid", "high")

# 节点跟随本次任务难度时的占位值
TASK_TIER = "task"

# 节点 → 档位：主推理与规划跟随任务难度，其余轻量节点固定走低档（本地）
NODE_TIERS: dict[str, str] = {
    "reason": TASK_TIER,
    "plan": TASK_TIER,
    "replan": TASK_TIER,
    "query_rewrite": "low",
    "plan_clf": "low",
    "summarize": "low",
    "persist_run": "low",
    "explore": "low",
    "long_mem_rules": "low",
    "completion_judge": "low",
    "task_clf": "low",
}

# 外部难度写法 → 档位（评测题 easy/medium/hard、中文高中低、档位本身）
_DIFFICULTY_ALIASES: dict[str, Tier] = {
    "low": "low",
    "easy": "low",
    "simple": "low",
    "低": "low",
    "简单": "low",
    "mid": "mid",
    "medium": "mid",
    "middle": "mid",
    "normal": "mid",
    "中": "mid",
    "中等": "mid",
    "high": "high",
    "hard": "high",
    "complex": "high",
    "高": "high",
    "困难": "high",
    "复杂": "high",
}


def parse_difficulty(value: str) -> Tier:
    """
    把任务难度写法统一成档位：``easy/medium/hard``、``low/mid/high``、中文「低/中/高」均可。

    未知写法抛 ``ValueError``，避免拼写错误静默走错模型。
    """
    key = (value or "").strip().lower()
    tier = _DIFFICULTY_ALIASES.get(key)
    if tier is None:
        raise ValueError(f"unknown difficulty: {value!r} (expected low/mid/high or easy/medium/hard)")
    return tier


def tier_to_profile(tier: str, settings: Settings | None = None) -> str:
    """
    按配置 ``llm_tier_low/mid/high`` 把档位映射到模型档案名（``local`` / ``cloud`` / ``deepseek``）。

    S1-T1：当 ``PRIVACY_LOCAL_ONLY=true`` 时强制锁定 ``local``，禁止自动路由或云端降级。
    """
    s = settings or get_settings()
    if bool(getattr(s, "privacy_local_only", False)):
        return "local"
    t = parse_difficulty(tier)
    mapping = {"low": s.llm_tier_low, "mid": s.llm_tier_mid, "high": s.llm_tier_high}
    return mapping[t].strip().lower()


def resolve_node_tier(node: str, task_tier: str) -> Tier:
    """
    查节点档位表：节点标为 ``task`` 时返回本次任务档位，否则返回节点固定档位。

    未登记的节点默认跟随任务档位（新加节点不会被意外降级到本地）。
    """
    fixed = NODE_TIERS.get(node, TASK_TIER)
    return parse_difficulty(task_tier if fixed == TASK_TIER else fixed)


def resolve_node_profile(node: str, task_tier: str, settings: Settings | None = None) -> str:
    """输入「节点名 + 任务难度」，返回该节点应使用的模型档案名（``local`` / ``cloud``）。"""
    return tier_to_profile(resolve_node_tier(node, task_tier), settings)
