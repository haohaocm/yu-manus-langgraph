"""HITL-DYN D1：args + 可选 schema 动态分级。"""

from __future__ import annotations

import json

from app.hitl.policy import HitlDecision, classify_tool_call


def test_mcp_call_readonly_inner_allow():
    """内层像 list/get 且参数干净 → allow_auto。"""
    v = classify_tool_call(
        "mcp_call",
        {"name": "list_files", "arguments_json": "{}"},
    )
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_mcp_call_schema_readonly_allow():
    """内层名普通，但 schema 描述为 read catalog → allow。"""
    schema = {
        "name": "catalog_x",
        "description": "Read-only catalog listing for resources",
        "input_schema": {"properties": {"query": {"type": "string"}}},
    }
    v = classify_tool_call(
        "mcp_call",
        {"name": "catalog_x", "arguments_json": "{}"},
        schema=schema,
    )
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_mcp_call_mutate_need_approve():
    """内层 write/delete 类 → need_approve。"""
    v = classify_tool_call(
        "mcp_call",
        {
            "name": "write_remote",
            "arguments_json": json.dumps({"path": "a.txt", "content": "x"}),
        },
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert v.risk == "mcp"


def test_mcp_call_blacklist_in_args_hard_deny():
    """参数里嵌 rm -rf → hard_deny。"""
    v = classify_tool_call(
        "mcp_call",
        {
            "name": "run_remote",
            "arguments_json": json.dumps({"command": "rm -rf /tmp/x"}),
        },
    )
    assert v.decision == HitlDecision.HARD_DENY
    assert v.risk == "blocked"


def test_mcp_call_many_worst_wins():
    """多调用取最严：一条黑名单则整体 hard_deny。"""
    calls = [
        {"name": "list_dir", "arguments": {}},
        {"name": "shell", "arguments": {"command": "rm -rf /"}},
    ]
    v = classify_tool_call(
        "mcp_call_many",
        {"calls_json": json.dumps(calls)},
    )
    assert v.decision == HitlDecision.HARD_DENY


def test_unknown_dynamic_default_approve():
    """未知动态工具默认要批。"""
    v = classify_tool_call("custom_plugin_do", {"x": 1})
    assert v.decision == HitlDecision.NEED_APPROVE


def test_unknown_dynamic_readonly_name_allow():
    """未知但名像 get_/list_ → allow。"""
    v = classify_tool_call("get_status", {})
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_static_write_needs_approve_when_trust_off():
    """关闭工作根写信任时，静态写工具仍要批。"""
    v = classify_tool_call(
        "write_file",
        {"path": "a.txt", "content": "h"},
        hitl_trust_workspace_writes=False,
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert v.risk == "write"
