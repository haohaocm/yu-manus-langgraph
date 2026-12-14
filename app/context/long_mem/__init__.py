"""跨会话长期记忆（LONG-MEM）：规则 agent.md + 偏好 preferences.md。

V0：路径/分区/只读 load。V1：LongMemory cache + 开跑 refresh + reason 注入。
V2/V3：抽取与写盘（集中在 LongMemory 类上扩展）。
"""

from app.context.long_mem.layout import (
    SECTION_AUTO,
    SECTION_HUMAN,
    ensure_agent_md_skeleton,
    parse_agent_md_sections,
    render_agent_md,
)
from app.context.long_mem.load import LongMemSnapshot, load_long_mem
from app.context.long_mem.paths import (
    AGENT_MD_FILENAME,
    PREFERENCES_MD_FILENAME,
    agent_md_path,
    preferences_md_path,
)
from app.context.long_mem.rules_intent import (
    RememberRulesIntent,
    match_remember_rules_intent,
)
from app.context.long_mem.store import (
    LongMemory,
    PrefUpdateOutcome,
    RememberRulesOutcome,
    format_long_mem_reason_block,
    get_long_memory,
    refresh_long_mem_on_ingress,
)

__all__ = [
    "AGENT_MD_FILENAME",
    "PREFERENCES_MD_FILENAME",
    "SECTION_HUMAN",
    "SECTION_AUTO",
    "agent_md_path",
    "preferences_md_path",
    "ensure_agent_md_skeleton",
    "parse_agent_md_sections",
    "render_agent_md",
    "LongMemSnapshot",
    "load_long_mem",
    "LongMemory",
    "RememberRulesOutcome",
    "PrefUpdateOutcome",
    "RememberRulesIntent",
    "match_remember_rules_intent",
    "get_long_memory",
    "refresh_long_mem_on_ingress",
    "format_long_mem_reason_block",
]
