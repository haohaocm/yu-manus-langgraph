"""
重规划：组装喂给 replan 节点的上下文（用户目标、旧清单、失败步、近期工具错误）。

不调用 LLM；节点侧负责 invoke 与写回 state。
"""

from __future__ import annotations

from typing import Any

from app.plan.models import Plan
from app.plan.progress import tool_result_is_success


def describe_failed_step(plan: Plan) -> str:
    """找出当前清单中标记为 failed 的步骤说明；没有则返回空串。"""
    if plan.skipped or not plan.steps:
        return ""
    for i, status in enumerate(plan.statuses):
        if status == "failed":
            title = plan.steps[i] if i < len(plan.steps) else "?"
            return f"step {i + 1}/{len(plan.steps)}: {title}"
    # 若 cursor 停在某步但尚未标 failed，仍给出焦点步
    idx = int(plan.step_index)
    if 0 <= idx < len(plan.steps):
        return f"focus step {idx + 1}/{len(plan.steps)}: {plan.steps[idx]}"
    return ""


def recent_tool_failures(messages: list[Any], *, limit: int = 3) -> list[str]:
    """从消息尾部收集最近若干条失败工具结果（name + 内容预览）。"""
    out: list[str] = []
    for msg in reversed(messages or []):
        name = getattr(msg, "name", None)
        content = getattr(msg, "content", None)
        if name is None and content is None:
            continue
        # 只要像 ToolMessage 的
        type_name = type(msg).__name__
        if type_name != "ToolMessage" and not hasattr(msg, "tool_call_id"):
            continue
        text = str(content if content is not None else "")
        if tool_result_is_success(str(name or ""), text):
            continue
        preview = text.strip().replace("\n", " ")
        if len(preview) > 240:
            preview = preview[:239] + "…"
        out.append(f"{name}: {preview}")
        if len(out) >= limit:
            break
    out.reverse()
    return out


def should_enter_replan(state: dict[str, Any] | None, *, max_replans: int = 2) -> bool:
    """
    判断 tools 之后是否应进入 replan 节点。

    条件：存在计划、某步为 failed、且 replan_count < max_replans。
    终态（如已 terminate）由调用方先排除。
    """
    plan = Plan.from_state(state)
    if plan.skipped or not plan.steps:
        return False
    if int(plan.replan_count) >= max(0, int(max_replans)):
        return False
    return any(s == "failed" for s in plan.statuses)


def build_replan_human_message(state: dict[str, Any] | None) -> str:
    """
    组装 replan 节点发给模型的 HumanMessage 正文。

    含：用户目标、旧 plan 版本与步骤、失败步、blockers、近期工具失败摘要。
    """
    raw = state or {}
    plan = Plan.from_state(raw)
    from app.plan.messages import first_user_text

    user_q = first_user_text(list(raw.get("messages") or [])) or "(unknown user task)"
    failed = describe_failed_step(plan)
    blockers = str(plan.blockers or raw.get("plan_blockers") or "").strip()
    tool_fails = recent_tool_failures(list(raw.get("messages") or []))

    old_lines: list[str] = []
    if plan.skipped or not plan.steps:
        old_lines.append("(no previous plan steps)")
    else:
        old_lines.append(
            f"version={plan.version} replan_count={plan.replan_count} "
            f"cursor_index={plan.step_index}"
        )
        for i, title in enumerate(plan.steps):
            st = plan.statuses[i] if i < len(plan.statuses) else "pending"
            old_lines.append(f"  {i + 1}. [{st}] {title}")

    fail_block = "\n".join(f"- {x}" for x in tool_fails) if tool_fails else "- (none captured)"

    return (
        f"User task (unchanged goal):\n{user_q}\n\n"
        f"Previous plan:\n" + "\n".join(old_lines) + "\n\n"
        f"Failed / focus step:\n{failed or '(not specified)'}\n\n"
        f"Blockers note:\n{blockers or '(none)'}\n\n"
        f"Recent failed tool results:\n{fail_block}\n\n"
        "Produce a NEW JSON plan that replaces the previous plan. "
        "Keep the same user goal. Prefer remaining work; do not delete conversation history "
        "(it stays in the thread). Return JSON now."
    )
