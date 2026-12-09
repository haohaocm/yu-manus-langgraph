"""HITL：工作根内 run_shell 信任免批；cwd 出逃 → need_approve；黑名单仍 hard_deny。"""

from __future__ import annotations

from pathlib import Path

from app.hitl.policy import HitlDecision, classify_tool_call


def test_shell_trust_on_inside_cwd_allow_auto(tmp_path: Path):
    """信任开且 cwd 在工作根内 → allow_auto。"""
    v = classify_tool_call(
        "run_shell",
        {"command": 'python -c "print(1)"', "working_directory": "."},
        hitl_trust_workspace_shell=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.ALLOW_AUTO
    assert "trusted" in v.reason.lower() or "HITL_TRUST_WORKSPACE_SHELL" in v.reason
    assert v.risk == "shell"


def test_shell_trust_on_default_cwd_allow_auto(tmp_path: Path):
    """缺省 working_directory（.）同样根内免批。"""
    v = classify_tool_call(
        "run_shell",
        {"command": "pytest -q"},
        hitl_trust_workspace_shell=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_shell_trust_on_cwd_escape_need_approve(tmp_path: Path):
    """cwd 含 .. 出逃 → need_approve。"""
    v = classify_tool_call(
        "run_shell",
        {"command": "echo hi", "working_directory": "../outside"},
        hitl_trust_workspace_shell=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert "outside" in v.reason.lower() or "escape" in v.reason.lower() or "cwd" in v.reason.lower()
    assert v.risk == "shell"


def test_shell_trust_on_absolute_outside_need_approve(tmp_path: Path):
    """根外绝对 cwd → need_approve。"""
    outside = tmp_path.parent / "not_ws_cwd"
    v = classify_tool_call(
        "run_shell",
        {"command": "echo hi", "working_directory": str(outside)},
        hitl_trust_workspace_shell=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE


def test_shell_trust_off_inside_still_need_approve(tmp_path: Path):
    """信任关：即便 cwd 在根内也要批。"""
    v = classify_tool_call(
        "run_shell",
        {"command": 'python -c "print(1)"'},
        hitl_trust_workspace_shell=False,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert v.risk == "shell"


def test_shell_blacklist_still_hard_deny_when_trusted(tmp_path: Path):
    """信任开也不能放行黑名单命令。"""
    v = classify_tool_call(
        "run_shell",
        {"command": "rm -rf /tmp/demo"},
        hitl_trust_workspace_shell=True,
        workspace_root=tmp_path,
    )
    assert v.decision == HitlDecision.HARD_DENY
    assert v.risk == "blocked"


def test_write_trust_and_shell_trust_independent(tmp_path: Path):
    """写信任开、shell 信任关：写免批、shell 仍要批。"""
    w = classify_tool_call(
        "write_file",
        {"path": "a.txt", "content": "x"},
        hitl_trust_workspace_writes=True,
        hitl_trust_workspace_shell=False,
        workspace_root=tmp_path,
    )
    s = classify_tool_call(
        "run_shell",
        {"command": "echo 1"},
        hitl_trust_workspace_writes=True,
        hitl_trust_workspace_shell=False,
        workspace_root=tmp_path,
    )
    assert w.decision == HitlDecision.ALLOW_AUTO
    assert s.decision == HitlDecision.NEED_APPROVE
