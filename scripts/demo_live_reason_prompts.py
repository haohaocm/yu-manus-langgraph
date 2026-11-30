"""
真模型演示：用 CA-7 E7 题，打印每一轮 reason 拼好的 HumanMessage。

测前请 ensure_env；测后可 stop_env。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage

# 项目根
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    """跑 E7 真模型题并逐轮打印 reason 的 Plan+NEXT_STEP 全文。"""
    from evals.ca7.runners import _mk_ca7_workdir, _probe_qwen, _reset_singletons
    from app.llm import build_chat_model
    from app.manus import run_manus
    from app.prompts import NEXT_STEP_PROMPT
    from app.tools.loader import load_agent_tools

    err = _probe_qwen()
    if err:
        print(f"[FAIL] Qwen 不可用: {err}")
        sys.exit(1)

    # 评测库原题 E7
    user = (
        "请只用 write_file 把文本 ca7-live-e7 写入 outputs/ca7_e7.txt，"
        "成功后 terminate，outcome=success。不要跑 shell。"
    )
    root = _mk_ca7_workdir("ca7_live_prompt_")
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()

    captures: list[str] = []
    llm = build_chat_model()
    orig_generate = llm._generate

    def spy_generate(messages: list, stop: list[str] | None = None, **kwargs: Any):
        """拦截真模型 invoke，仅记录 reason 的末尾 HumanMessage。"""
        for msg in reversed(messages):
            if isinstance(msg, HumanMessage) and "Based on user needs" in str(
                msg.content or ""
            ):
                text = str(msg.content or "")
                captures.append(text)
                n = len(captures)
                print("\n" + "=" * 72)
                print(f"reason 第 {n} 次 — 拼装后的 HumanMessage 全文")
                print("=" * 72)
                print(text)
                print("=" * 72 + "\n")
                break
        return orig_generate(messages, stop=stop, **kwargs)

    llm._generate = spy_generate  # type: ignore[method-assign]

    print(f"题目(E7): {user}")
    print(f"WORKSPACE_ROOT={root}")
    out = run_manus(
        user,
        model=llm,
        max_steps=10,
        tools=load_agent_tools(persist_long_results=False),
        use_checkpoint=False,
        persist_event_log=False,
    )

    out_path = ROOT / "artifacts" / "plan_prompt_demos" / "live_e7_reason_prompts.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 真模型 E7：每轮 reason HumanMessage\n\n",
        f"- 用户：{user}\n",
        f"- status={out.get('status')} steps={out.get('steps')} "
        f"plan_skipped={out.get('plan_skipped')} plan={out.get('plan')!r} "
        f"index={out.get('plan_step_index')} plan_status={out.get('plan_status')}\n",
        f"- answer={(out.get('answer') or '')[:200]!r}\n",
    ]
    for i, text in enumerate(captures, 1):
        has_plan = text.strip().startswith("Current task plan")
        lines.append(f"\n## reason 第 {i} 次（含 Plan 块={has_plan}）\n\n```text\n")
        lines.append(text)
        lines.append("\n```\n")
    # 附带说明 NEXT_STEP 恒定段长度
    lines.append(
        f"\n---\nNEXT_STEP_PROMPT 字符数={len(NEXT_STEP_PROMPT)} "
        f"（有 Plan 时拼在 Plan 块后的固定提示）\n"
    )
    out_path.write_text("".join(lines), encoding="utf-8")
    print(f"\n结果 status={out.get('status')} plan_index={out.get('plan_step_index')}")
    print(f"共捕获 {len(captures)} 轮 reason 提示 → {out_path}")


if __name__ == "__main__":
    main()
