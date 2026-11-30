"""演示：投影给出落盘 path → 假模型 read_file 回查密钥。

用法（仓库根、已激活 venv）::

    python -m scripts.demo_ctx1_e_recover
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from langchain_core.messages import AIMessage

# 保证可 import app
import sys

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.config import get_settings
from app.manus import run_manus
from app.tools.fs_tools import read_file
from app.tools.local_tools import terminate
from tests.test_phase1_manus_graph import ScriptedChatModel

SECRET = "CTX1-E-SECRET-TOKEN-42"
REL = "artifacts/tool_outputs/old_echo.txt"


def main() -> int:
    """跑一遍回查演示并打印结果。"""
    runs = _ROOT / "artifacts" / "ca7_runs"
    runs.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="ctx1_e_demo_", dir=str(runs)))
    (tmp / REL).parent.mkdir(parents=True, exist_ok=True)
    (tmp / REL).write_text(f"secret={SECRET}\n", encoding="utf-8")

    os.environ["WORKSPACE_ROOT"] = str(tmp)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    os.environ["CONTEXT_SUMMARY_ENABLED"] = "true"
    os.environ["CONTEXT_SUMMARY_MODE"] = "rules"
    get_settings.cache_clear()

    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="read",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": REL},
                        "id": "1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="term",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"reason": "recovered", "outcome": "success"},
                        "id": "2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content=f"密钥是 {SECRET}。"),
        ]
    )
    out = run_manus(
        f"请 read_file {REL} 并报告 secret，然后结束。",
        model=model,
        max_steps=6,
        tools=[read_file, terminate],
    )
    print("workspace:", tmp)
    print("status:", out.get("status"))
    print("answer:", out.get("answer"))
    print("logs:")
    for line in out.get("step_logs") or []:
        print(" ", line)
    ok = out.get("status") == "completed" and SECRET in (out.get("answer") or "")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
