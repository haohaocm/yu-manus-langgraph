"""HITL：工作根内写盘信任免批；路径出逃 → need_approve。"""

from __future__ import annotations

from pathlib import Path

from app.hitl.policy import HitlDecision, classify_tool_call


def test_trust_on_inside_workspace_allow_auto(tmp_path: Path):
    """信任开且 path 在工作根内 → allow_auto。"""
    v = classify_tool_call(
        "write_file",
        {"path": "new_ui/stream.html", "content": "<html></html>"},
        hitl_trust_workspace_writes=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.ALLOW_AUTO
    assert "trusted" in v.reason.lower() or "WORKSPACE_ROOT" in v.reason
    assert v.risk == "write"


def test_trust_on_str_replace_inside_allow_auto(tmp_path: Path):
    """str_replace 同样适用根内免批。"""
    v = classify_tool_call(
        "str_replace",
        {"path": "a.py", "old": "x", "new": "y"},
        hitl_trust_workspace_writes=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_trust_on_escape_need_approve(tmp_path: Path):
    """路径出逃（含 ..）→ need_approve，不 hard_deny。"""
    v = classify_tool_call(
        "write_file",
        {"path": "../outside.txt", "content": "nope"},
        hitl_trust_workspace_writes=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert "outside" in v.reason.lower() or "escape" in v.reason.lower()
    assert v.risk == "write"


def test_trust_on_absolute_outside_need_approve(tmp_path: Path):
    """根外绝对路径 → need_approve。"""
    outside = tmp_path.parent / "not_ws_file.txt"
    v = classify_tool_call(
        "write_file",
        {"path": str(outside), "content": "x"},
        hitl_trust_workspace_writes=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE


def test_trust_off_inside_still_need_approve(tmp_path: Path):
    """信任关：即便在根内也要批。"""
    v = classify_tool_call(
        "write_file",
        {"path": "ok.txt", "content": "x"},
        hitl_trust_workspace_writes=False,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE


def test_shell_still_need_approve_when_write_trusted_shell_off(tmp_path: Path):
    """写信任开、shell 信任关：普通命令仍要批（两开关独立）。"""
    v = classify_tool_call(
        "run_shell",
        {"command": "python -c \"print(1)\""},
        hitl_trust_workspace_writes=True,
        hitl_trust_workspace_shell=False,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert v.risk == "shell"
