"""DIFF-CLF：规则兜底难度分类器（按可读规则表给题面打分，输出 low/mid/high 与理由）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.routing.tiers import Tier


@dataclass(frozen=True)
class Rule:
    """单条难度加分规则：命中正则即累加对应分值。"""

    name: str
    pattern: re.Pattern[str]
    score: int
    desc: str


@dataclass(frozen=True)
class DifficultyVerdict:
    """难度判定结果：档位、总分、命中的规则理由列表与判定来源（rules / default）。"""

    tier: Tier
    score: int
    reasons: list[str]
    source: str  # "rules" | "default"


# 只读问答信号：命中且无明显修改意图时直接判 low
_READONLY_RE = re.compile(
    r"只读|不要修改任何文件|不修改任何文件|不要改代码|定义在哪个文件|说明用途|解释一下|是什么意思|在哪里定义"
)

# 题面中出现的文件名（常见代码 / 配置 / 文档后缀），去重后按数量加分
_FILE_RE = re.compile(
    r"(?<![A-Za-z0-9_/.-])([A-Za-z0-9_./-]+\.(?:py|json|md|txt|ya?ml|toml|ini|cfg|js|ts|tsx|jsx|java|go|rs|sql|sh|ps1))\b",
    re.IGNORECASE,
)

# 编号或无序列表项（如 "1. xxx" 或行首 "- xxx"），用于判断需求条数
_NUMBERED_ITEM_RE = re.compile(r"(?:^|[\s；;])(\d{1,2})\s*[.、)]\s*")
_BULLET_ITEM_RE = re.compile(r"(?m)^\s*[-*•]\s+\S")

# 单纯修复信号（0 分，但计入理由，避免明确的小修复落入「未命中规则 → 默认 mid」）
_SIMPLE_FIX_RE = re.compile(r"修复|修正|改一下|修一下")

# 核心规则表：以数据形式声明，调分值只需改此处，不必改分类逻辑
RULES: tuple[Rule, ...] = (
    Rule(
        name="新增/实现",
        pattern=re.compile(r"新增|增加|新建|添加|加\s*--?[A-Za-z0-9_-]+|(?<!里的)(?<!现有)实现"),
        score=1,
        desc="涉及新增功能、文件、参数或完整实现",
    ),
    Rule(
        name="跨文件/重命名/重构",
        pattern=re.compile(r"重命名|所有调用点|跨文件|跨模块|重构|同步更新"),
        score=1,
        desc="涉及多处同步改动或重构",
    ),
    Rule(
        name="结构性问题",
        pattern=re.compile(r"循环导入|包结构|模块依赖|架构|依赖环"),
        score=2,
        desc="涉及包/模块级结构问题",
    ),
    Rule(
        name="整体实现",
        pattern=re.compile(r"全部方法|整个类|完整实现|所有方法"),
        score=1,
        desc="需要实现整个类或全部方法，工作量高于单函数",
    ),
    Rule(
        name="质量要求高",
        pattern=re.compile(r"能(?:真正)?发现(?:实现里的)?错误|至少覆盖|全面测试|边界条件"),
        score=2,
        desc="对测试覆盖面或正确性验证要求高",
    ),
)


def count_mentioned_files(prompt: str) -> list[str]:
    """提取题面中提到的文件名（小写去重并保序），供文件数规则计分。"""
    seen: dict[str, None] = {}
    for m in _FILE_RE.finditer(prompt or ""):
        seen.setdefault(m.group(1).lower(), None)
    return list(seen)


def count_numbered_items(prompt: str) -> int:
    """统计题面中列表需求条数（编号列表 `1. 2.` 与行首无序列表 `- xxx` 取较大值）。"""
    text = prompt or ""
    numbered = len({int(m.group(1)) for m in _NUMBERED_ITEM_RE.finditer(text)})
    bulleted = len(_BULLET_ITEM_RE.findall(text))
    return max(numbered, bulleted)


def _score_to_tier(score: int) -> Tier:
    """按阈值把总分映射为档位：0～1 → low，2～3 → mid，≥4 → high。"""
    if score <= 1:
        return "low"
    if score <= 3:
        return "mid"
    return "high"


def classify_difficulty(prompt: str) -> DifficultyVerdict:
    """
    按规则表给题面打分并映射难度档位（low / mid / high）。

    - 空题面：返回 ``mid``（``source="default"``）；
    - 命中只读问答：直接返回 ``low``（``source="rules"``）；
    - 其余情况按「文件数 + 需求条数 + RULES」累加分值；若一条都未命中，兜底返回 ``mid``（``source="default"``）。
    """
    text = (prompt or "").strip()
    if not text:
        return DifficultyVerdict(tier="mid", score=0, reasons=["空题面，默认 mid"], source="default")

    if _READONLY_RE.search(text):
        return DifficultyVerdict(tier="low", score=0, reasons=["只读问答(直接low)"], source="rules")

    score = 0
    reasons: list[str] = []

    files = count_mentioned_files(text)
    if len(files) >= 3:
        score += 2
        reasons.append(f"文件数={len(files)}(+2)")
    elif len(files) == 2:
        score += 1
        reasons.append(f"文件数={len(files)}(+1)")

    items = count_numbered_items(text)
    if items >= 3:
        score += 1
        reasons.append(f"需求条数={items}(+1)")

    for rule in RULES:
        if rule.pattern.search(text):
            score += rule.score
            reasons.append(f"{rule.name}(+{rule.score})")

    if not reasons and _SIMPLE_FIX_RE.search(text):
        reasons.append("简单修复(+0)")

    if not reasons:
        return DifficultyVerdict(tier="mid", score=0, reasons=["未命中规则，默认 mid"], source="default")

    return DifficultyVerdict(tier=_score_to_tier(score), score=score, reasons=reasons, source="rules")
