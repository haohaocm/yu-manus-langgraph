"""
S5-T4 EDIT-AB：编辑反馈对照实验（固定本地模型、转义修复与先读策略，只切换 ``str_replace_diff_hint_enabled``）。

核心指标：
- ``hint_triggers``：断点提示触发次数（``old text not found`` 且含 ``; mismatch:``）；
- ``first_fail_events`` / ``next_edit_fixed_count`` / ``next_edit_fix_rate``：
  首次编辑失败后，同一文件紧随其后的**下一次** ``str_replace`` 即改对的次数与比例；
- ``extra_read_calls``：发生首次编辑失败之后额外产生的 ``read_file`` 调用次数；
- ``final_pass_rate``：多次重复运行的最终验收通过率；
- 当实验组 ``hint_triggers == 0`` 时显式标 ``verdict="insufficient_evidence"``。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Callable, Sequence

from langchain_core.messages import AIMessage, ToolMessage

from app.tools.fs_write import DIFF_HINT_MARKER

_NOT_FOUND_RE = re.compile(r"error: old text not found in (.+?); ")
_OK_REPLACE_RE = re.compile(r"ok path=(\S+) bytes=\d+ replacements=")


@dataclass(frozen=True)
class EditAbFixedConfig:
    """EDIT-AB 固定实验控制变量（两组必须一致，唯一自变量是 ``diff_hint_enabled``）。"""

    llm_profile: str = "local"
    str_replace_unescape_enabled: bool = True
    read_before_edit_enabled: bool = True
    read_before_edit_stale_check: bool = True
    read_before_edit_relax_unique_str_replace: bool = False
    repeats: int = 3


@dataclass(frozen=True)
class EditRunOutcome:
    """单题、单次重复在某个提示开关状态下的编辑反馈观测记录。"""

    task_id: str
    repeat: int
    diff_hint_enabled: bool
    final_passed: bool
    first_fail_events: int
    hint_triggers: int
    next_edit_fixed: int
    extra_read_calls: int

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典。"""
        return asdict(self)


def analyze_edit_trace(messages: Sequence[Any]) -> dict[str, int]:
    """
    扫描一轮对话消息，精确提取 ``str_replace`` 首次失败后的编辑恢复指标：

    - ``first_fail_events``：每个文件首次出现 ``old text not found`` 的事件数；
    - ``hint_triggers``：其中包含 ``DIFF_HINT_MARKER``（`; mismatch:`）的次数；
    - ``next_edit_fixed``：首次失败之后，同一文件**紧接着的下一次** ``str_replace`` 就直接 ``ok`` 的次数；
    - ``extra_read_calls``：在任意一次 ``old text not found`` 之后额外调用的 ``read_file`` 次数。
    """
    call_meta: dict[str, tuple[str, dict[str, Any]]] = {}
    for m in messages or []:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls or []:
                cid = str(tc.get("id") or "")
                if cid:
                    args = tc.get("args") or {}
                    call_meta[cid] = (str(tc.get("name") or ""), args if isinstance(args, dict) else {})

    first_failed_seen: set[str] = set()
    awaiting_next_edit: set[str] = set()
    any_fail_happened = False

    first_fail_events = 0
    hint_triggers = 0
    next_edit_fixed = 0
    extra_read_calls = 0

    for m in messages or []:
        if not isinstance(m, ToolMessage):
            continue
        cid = str(m.tool_call_id or "")
        cname, cargs = call_meta.get(cid, (str(m.name or ""), {}))
        tool_name = str(m.name or "").strip() or cname
        text = (m.content if isinstance(m.content, str) else str(m.content)).lstrip()

        if tool_name == "read_file":
            if any_fail_happened:
                extra_read_calls += 1
            continue

        if tool_name != "str_replace":
            continue

        m_nf = _NOT_FOUND_RE.match(text)
        if m_nf:
            path = m_nf.group(1).strip()
            any_fail_happened = True
            if DIFF_HINT_MARKER in text:
                hint_triggers += 1
            if path not in first_failed_seen:
                first_failed_seen.add(path)
                first_fail_events += 1
                awaiting_next_edit.add(path)
            elif path in awaiting_next_edit:
                # 首次失败后的下一次修改仍然失败：取消等待（不算下一改即修好）
                awaiting_next_edit.discard(path)
            continue

        m_ok = _OK_REPLACE_RE.match(text)
        if m_ok:
            path = m_ok.group(1).strip()
            if path in awaiting_next_edit:
                next_edit_fixed += 1
                awaiting_next_edit.discard(path)
            continue

        # 其余针对等待中文件的 str_replace 错误也结束「下一次修改」窗口
        raw_path = str(cargs.get("path") or "").strip()
        if raw_path and raw_path in awaiting_next_edit:
            awaiting_next_edit.discard(raw_path)

    return {
        "first_fail_events": first_fail_events,
        "hint_triggers": hint_triggers,
        "next_edit_fixed": next_edit_fixed,
        "extra_read_calls": extra_read_calls,
    }


# 执行器签名：(task_id, repeat, diff_hint_enabled, fixed_cfg) -> (messages, final_passed)
EditAbExecutor = Callable[[str, int, bool, EditAbFixedConfig], tuple[Sequence[Any], bool]]


def summarize_edit_ab(
    outcomes: Sequence[EditRunOutcome],
    *,
    fixed_config: EditAbFixedConfig | None = None,
) -> dict[str, Any]:
    """
    汇总 ``hint_on`` 与 ``hint_off`` 两组重复运行结果：

    分别报告提示触发数、首次失败后下一次改对比例、额外读文件次数与最终成功率；
    当实验组（``hint_on``）提示触发数 == 0 时明确标注 ``verdict="insufficient_evidence"``。
    """
    cfg = fixed_config or EditAbFixedConfig()

    def _agg(rows: list[EditRunOutcome]) -> dict[str, Any]:
        n = len(rows)
        fails = sum(r.first_fail_events for r in rows)
        fixed = sum(r.next_edit_fixed for r in rows)
        triggers = sum(r.hint_triggers for r in rows)
        extra_reads = sum(r.extra_read_calls for r in rows)
        passed = sum(1 for r in rows if r.final_passed)
        return {
            "runs": n,
            "hint_triggers": triggers,
            "first_fail_events": fails,
            "next_edit_fixed": fixed,
            "next_edit_fix_rate": round(fixed / fails, 4) if fails > 0 else None,
            "extra_read_calls_total": extra_reads,
            "extra_read_calls_avg": round(extra_reads / n, 3) if n > 0 else 0.0,
            "final_passed": passed,
            "final_pass_rate": round(passed / n, 4) if n > 0 else 0.0,
        }

    on_rows = [r for r in outcomes if r.diff_hint_enabled]
    off_rows = [r for r in outcomes if not r.diff_hint_enabled]
    on_stat = _agg(on_rows)
    off_stat = _agg(off_rows)

    if on_stat["hint_triggers"] == 0:
        verdict = "insufficient_evidence"
        reason = "实验组断点提示触发次数为 0，证据不足，无法宣称提示带来收益"
    else:
        on_fix = on_stat["next_edit_fix_rate"] or 0.0
        off_fix = off_stat["next_edit_fix_rate"] or 0.0
        if on_stat["final_pass_rate"] >= off_stat["final_pass_rate"] and on_fix > off_fix:
            verdict = "hint_beneficial"
            reason = (
                f"触发 {on_stat['hint_triggers']} 次，首次失败后下一次改对率 "
                f"{off_fix:.1%} -> {on_fix:.1%}，最终成功率不降"
            )
        else:
            verdict = "no_clear_gain"
            reason = "已触发提示，但未同时带来下一次改对率与最终成功率的正向改善"

    return {
        "fixed_config": asdict(cfg),
        "hint_on": on_stat,
        "hint_off": off_stat,
        "verdict": verdict,
        "reason": reason,
        "outcomes": [r.to_dict() for r in outcomes],
    }


def run_edit_ab_experiment(
    task_ids: Sequence[str],
    executor: EditAbExecutor,
    *,
    fixed_config: EditAbFixedConfig | None = None,
) -> dict[str, Any]:
    """在固定控制变量下，对每道题重复跑 ``hint_off`` 与 ``hint_on`` 两组并产出完整对照报告。"""
    cfg = fixed_config or EditAbFixedConfig()
    outcomes: list[EditRunOutcome] = []
    for tid in task_ids:
        for rep in range(1, cfg.repeats + 1):
            for hint_flag in (False, True):
                msgs, passed = executor(tid, rep, hint_flag, cfg)
                stats = analyze_edit_trace(msgs)
                outcomes.append(
                    EditRunOutcome(
                        task_id=tid,
                        repeat=rep,
                        diff_hint_enabled=hint_flag,
                        final_passed=bool(passed),
                        first_fail_events=stats["first_fail_events"],
                        hint_triggers=stats["hint_triggers"],
                        next_edit_fixed=stats["next_edit_fixed"],
                        extra_read_calls=stats["extra_read_calls"],
                    )
                )
    return summarize_edit_ab(outcomes, fixed_config=cfg)


__all__ = [
    "EditAbExecutor",
    "EditAbFixedConfig",
    "EditRunOutcome",
    "analyze_edit_trace",
    "run_edit_ab_experiment",
    "summarize_edit_ab",
]
