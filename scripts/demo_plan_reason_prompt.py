"""
演示：每轮 reason 发给模型的「Plan 注入块 + NEXT_STEP_PROMPT」全文。

假模型离线跑，不启实验室。用法：

  .\\.venv\\Scripts\\python.exe scripts\\demo_plan_reason_prompt.py
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatResult
from pydantic import PrivateAttr

from app.manus import run_manus
from app.prompts import NEXT_STEP_PROMPT
from app.tools.local_tools import get_phase1_tools
from tests.test_phase1_manus_graph import ScriptedChatModel


class CapturingScripted(ScriptedChatModel):
    """脚本模型：在 reason 调用时记录末尾 HumanMessage（计划块+NEXT_STEP）。"""

    _captures: list[dict[str, Any]] = PrivateAttr(default_factory=list)

    def _generate(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> ChatResult:
        """拦截 invoke 消息；仅记录 reason 的 next_prompt，跳过 plan 节点。"""
        for msg in reversed(messages):
            if not isinstance(msg, HumanMessage):
                continue
            text = str(msg.content or "")
            # plan 节点：User task + Return JSON；reason：含 NEXT_STEP 开头句
            if "Based on user needs" in text:
                has_plan = text.strip().startswith("Current task plan")
                plan_block = ""
                if has_plan and f"\n\n{NEXT_STEP_PROMPT}" in text:
                    plan_block, _rest = text.split(f"\n\n{NEXT_STEP_PROMPT}", 1)
                elif has_plan:
                    parts = text.split("\n\n", 1)
                    if len(parts) == 2 and parts[1].startswith("Based on user needs"):
                        plan_block = parts[0]
                self._captures.append(
                    {
                        "reason_call_index": len(self._captures) + 1,
                        "has_plan_block": has_plan,
                        "plan_block": plan_block,
                        "next_step_prompt": NEXT_STEP_PROMPT,
                        "full_human_message": text,
                    }
                )
            break
        return super()._generate(messages, stop=stop, **kwargs)


def _run_case(title: str, user: str, responses: list[AIMessage]) -> dict[str, Any]:
    """跑一个用例并收集 reason 提示。"""
    model = CapturingScripted(responses=responses)
    out = run_manus(
        user,
        model=model,
        max_steps=10,
        tools=get_phase1_tools(),
    )
    return {
        "title": title,
        "user": user,
        "status": out.get("status"),
        "plan": out.get("plan"),
        "plan_skipped": out.get("plan_skipped"),
        "plan_step_index": out.get("plan_step_index"),
        "plan_status": out.get("plan_status"),
        "reason_prompts": list(model._captures),
    }


def main() -> None:
    """跑两道题：有计划 / 无计划，并把全文写到 artifacts。"""
    cases = [
        _run_case(
            "有计划（复杂任务）",
            "请实现写文件功能并修复相关测试",
            [
                AIMessage(content='{"steps":["读现有代码","实现写文件","跑 pytest"]}'),
                AIMessage(
                    content="step1",
                    tool_calls=[
                        {
                            "name": "add",
                            "args": {"a": 1, "b": 1},
                            "id": "a1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(
                    content="step2",
                    tool_calls=[
                        {
                            "name": "add",
                            "args": {"a": 2, "b": 2},
                            "id": "a2",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(
                    content="done",
                    tool_calls=[
                        {
                            "name": "terminate",
                            "args": {"outcome": "success", "reason": "ok"},
                            "id": "t1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content="已按计划完成。"),
            ],
        ),
        _run_case(
            "无计划（简单算术）",
            "请计算 1+2，然后结束",
            [
                AIMessage(
                    content="add",
                    tool_calls=[
                        {
                            "name": "add",
                            "args": {"a": 1, "b": 2},
                            "id": "a1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(
                    content="done",
                    tool_calls=[
                        {
                            "name": "terminate",
                            "args": {"outcome": "success", "reason": "ok"},
                            "id": "t1",
                            "type": "tool_call",
                        }
                    ],
                ),
                AIMessage(content="结果是 3。"),
            ],
        ),
    ]

    out_dir = Path(__file__).resolve().parents[1] / "artifacts" / "plan_prompt_demos"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = out_dir / "latest_reason_prompts.md"
    lines: list[str] = ["# reason 注入演示（假模型）\n"]

    for case in cases:
        lines.append(f"\n## 问题：{case['title']}\n")
        lines.append(f"- 用户：`{case['user']}`\n")
        lines.append(
            f"- 结果：status={case['status']} plan_skipped={case['plan_skipped']} "
            f"plan={case['plan']!r} index={case['plan_step_index']} "
            f"status_list={case['plan_status']}\n"
        )
        for cap in case["reason_prompts"]:
            i = cap["reason_call_index"]
            lines.append(f"\n### reason 第 {i} 次调用\n")
            lines.append(f"- 是否含 Plan 块：{cap['has_plan_block']}\n")
            if cap["plan_block"]:
                lines.append("\n#### Plan 注入块\n\n```text\n")
                lines.append(cap["plan_block"])
                lines.append("\n```\n")
            else:
                lines.append("\n#### Plan 注入块\n\n（无 — 本轮只有 NEXT_STEP_PROMPT）\n")
            lines.append("\n#### NEXT_STEP_PROMPT（拼在 Plan 块之后）\n\n```text\n")
            lines.append(cap["next_step_prompt"])
            lines.append("\n```\n")
            lines.append("\n#### 完整 HumanMessage（Plan + NEXT_STEP 拼好后）\n\n```text\n")
            lines.append(cap["full_human_message"])
            lines.append("\n```\n")

    report.write_text("".join(lines), encoding="utf-8")
    print(report.read_text(encoding="utf-8"))
    print(f"\n---\n已写入: {report}")


if __name__ == "__main__":
    main()
