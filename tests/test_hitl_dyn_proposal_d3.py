"""HITL-DYN D3：MCP 提案对人可读（target + args 预览 + risk）。"""

from __future__ import annotations

from app.hitl.diff_preview import build_hitl_proposal
from app.hitl.policy import HitlDecision


def test_mcp_call_proposal_has_target_and_args_preview():
    """mcp_call 提案含内层工具名、参数 JSON、risk=mcp。"""
    p = build_hitl_proposal(
        "mcp_call",
        {
            "name": "delete_repo",
            "arguments_json": '{"repo": "prod-db", "force": true}',
        },
        hitl_enabled=True,
    )
    d = p.to_dict()
    assert p.verdict.decision == HitlDecision.NEED_APPROVE
    assert p.verdict.risk == "mcp"
    assert d["mcp_target"] == "delete_repo"
    assert "prod-db" in d["mcp_args_preview"]
    assert "delete_repo" in d["preview_text"]
    assert "MCP call" in d["preview_text"]
    assert d["meta"].get("kind") == "mcp"


def test_mcp_call_many_proposal_lists_targets():
    """mcp_call_many 展示批内多个 target。"""
    import json

    calls = [
        {"name": "write_note", "arguments": {"text": "a"}},
        {"name": "upload_blob", "arguments": {"path": "/tmp/x"}},
    ]
    p = build_hitl_proposal(
        "mcp_call_many",
        {"calls_json": json.dumps(calls)},
        hitl_enabled=True,
    )
    d = p.to_dict()
    assert "write_note" in d["mcp_target"]
    assert "upload_blob" in d["mcp_target"]
    assert "MCP batch" in d["preview_text"]
    assert d["meta"].get("call_count") == 2
    assert p.verdict.risk in {"mcp", "blocked"}


def test_write_file_proposal_unchanged_shape(tmp_path, monkeypatch):
    """回归：本地写文件仍有 path/diff，不受 MCP 字段干扰。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    from app.config import get_settings

    get_settings.cache_clear()
    p = build_hitl_proposal(
        "write_file",
        {"path": "outputs/a.txt", "content": "hi"},
        hitl_enabled=True,
        root=tmp_path,
    )
    assert p.path == "outputs/a.txt"
    assert p.mcp_target == ""
    assert "hi" in (p.preview_text or p.diff_text)
