"""PROMPT-SLIM T0：按需拼装精简提示词、关键词守卫与开关回退单测。"""

from __future__ import annotations

from app.prompts import (
    NEXT_STEP_PROMPT,
    build_next_step_prompt,
    is_reason_control_human,
)


def test_qa_minimal_drops_workspace_plan_and_mcp() -> None:
    """纯问答且无计划无 MCP：只发核心块，字符数缩短 80% 以上。"""
    p = build_next_step_prompt(task_type="qa", has_plan=False, has_mcp=False, slim=True)
    assert "[next_step]" in p
    assert "terminate" in p
    assert "workspace_info" not in p
    assert "str_replace" not in p
    assert "mcp_list_tools" not in p
    assert "HARD progress" not in p
    assert len(p) < len(NEXT_STEP_PROMPT) * 0.2


def test_explore_includes_read_tools_but_skips_write_shell() -> None:
    """只读探索：含读/搜工具路由，不含写文件与 run_shell 段。"""
    p = build_next_step_prompt(task_type="explore", has_plan=False, has_mcp=False, slim=True)
    assert "workspace_info" in p
    assert "grep" in p
    assert "semantic_search" in p
    assert "explore_codebase" in p
    assert "read_file" in p
    assert "str_replace" not in p
    assert "run_shell" not in p


def test_edit_typical_keeps_all_hard_rules_and_shrinks_over_half() -> None:
    """典型改码题（无计划无 MCP）：全部硬规则守卫仍在，长度比旧全量短 50% 以上。"""
    p = build_next_step_prompt(task_type="edit", has_plan=False, has_mcp=False, slim=True)
    # 关键硬规则守卫
    for token in (
        "workspace_info",
        "workspace_root_abs",
        "read_file",
        "str_replace",
        "write_file",
        "DELETES everything not in `content`",
        "never double-escape",
        "run_shell",
        'outcome="success"',
        'outcome="abandon"',
    ):
        assert token in p, f"missing hard rule token: {token}"
    assert "mcp_list_tools" not in p
    assert "HARD progress" not in p
    assert len(p) < len(NEXT_STEP_PROMPT) * 0.5


def test_plan_mcp_persisted_projection_are_injected_on_demand() -> None:
    """计划 / MCP / 大结果 / 投影块只在对应开关为 True 时出现。"""
    base = build_next_step_prompt(task_type="qa", slim=True)
    assert "HARD progress" not in base
    assert "mcp_list_tools" not in base
    assert "[tool_result_persisted]" not in base
    assert "[context_projection]" not in base

    full = build_next_step_prompt(
        task_type="edit",
        has_plan=True,
        has_mcp=True,
        has_persisted=True,
        has_projection=True,
        slim=True,
    )
    assert "HARD progress" in full
    assert "must NOT override" in full
    assert "mcp_list_tools" in full and "mcp_tool_schema" in full and "mcp_call" in full
    assert "[tool_result_persisted]" in full
    assert "[context_projection]" in full
    # 即使全块都开，压缩表述后仍明显短于旧版
    assert len(full) < len(NEXT_STEP_PROMPT) * 0.55


def test_slim_false_returns_legacy_full_prompt() -> None:
    """PROMPT_SLIM_ENABLED=false（slim=False）：原样回退旧全量 NEXT_STEP_PROMPT。"""
    assert build_next_step_prompt(task_type="qa", slim=False) == NEXT_STEP_PROMPT


def test_is_reason_control_human_recognizes_slim_block() -> None:
    """瘦身控制块（单独或与 workspace/policy 拼接）都能被识别为控制消息，不当成用户问。"""
    slim = build_next_step_prompt(task_type="edit", slim=True)
    assert is_reason_control_human(slim) is True
    assert is_reason_control_human("[workspace] abs=C:/x\n\n" + slim) is True
    assert is_reason_control_human("请帮我修复 pager.py 的分页 bug") is False
