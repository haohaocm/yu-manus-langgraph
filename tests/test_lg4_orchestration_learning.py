"""S4-T6（LG-4b/4c）编排学习单测：纯文本 completed 无工具事件、逐 checkpoint 标注与缺模型单列 unverified。"""

from __future__ import annotations

from pathlib import Path

from scripts.run_verification import (
    run_lg4b_live_probe,
    run_lg4c_plain_text_scenario,
)


def test_lg4c_plain_text_completed_zero_tools_and_annotated_checkpoints(
    tmp_path: Path,
) -> None:
    """无工具纯文本回答直接 completed、工具事件为 0、逐 checkpoint 标注消息角色/状态合并/路由边。"""
    res = run_lg4c_plain_text_scenario(checkpoint_path=tmp_path / "lg4c.sqlite")
    assert res["ok"] is True
    assert res["status"] == "completed"
    assert res["tool_event_count"] == 0
    assert res["verification_state"] == "not_required"
    assert "幂等性" in str(res["answer"])
    assert len(res["checkpoints"]) >= 1
    first = res["checkpoints"][0]
    assert "routing_edge" in first
    assert "message_roles" in first
    assert "add_messages" in first["state_merge_note"]


def test_lg4b_live_probe_unverified_when_disabled_or_model_unavailable() -> None:
    """默认关闭或显式开启但真模型不可达时，均明确单列为 unverified 而绝不假绿。"""
    off = run_lg4b_live_probe(enabled=False)
    assert off["attempted"] is False
    assert off["verification_state"] == "unverified"

    unreachable = run_lg4b_live_probe(
        enabled=True,
        model_url="http://127.0.0.1:1/unreachable-models",
    )
    assert unreachable["ok"] is False
    assert unreachable["verification_state"] == "unverified"
    assert "未验证" in unreachable["reason"]
