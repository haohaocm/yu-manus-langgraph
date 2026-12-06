"""上下文工程核心包：event log（全量）与投影（发给模型的窗口）。"""

from app.context.dump import dump_projected_messages
from app.context.events import EventLog, schedule_flush_events
from app.context.pointers import Pointer, build_pointers, format_pointers_block
from app.context.project import ModelContextBuild, build_model_context, project_messages
from app.context.summary import (
    SummaryAdvanceResult,
    advance_rolling_summary,
    compact_facts_with_llm,
    format_summary_block,
    update_rolling_summary,
    visible_summary_text,
)
from app.context.memory_layers import SHORT_TERM_KEYS, short_term_reset_values
from app.context.surface import filter_surface_messages, message_run_id
from app.context.window import Turn, segment_turns, split_recent_older

__all__ = [
    "EventLog",
    "schedule_flush_events",
    "dump_projected_messages",
    "project_messages",
    "build_model_context",
    "ModelContextBuild",
    "filter_surface_messages",
    "message_run_id",
    "SHORT_TERM_KEYS",
    "short_term_reset_values",
    "Turn",
    "segment_turns",
    "split_recent_older",
    "Pointer",
    "build_pointers",
    "format_pointers_block",
    "SummaryAdvanceResult",
    "update_rolling_summary",
    "advance_rolling_summary",
    "compact_facts_with_llm",
    "format_summary_block",
    "visible_summary_text",
]
