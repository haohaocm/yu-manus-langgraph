"""CA-6 S1：HITL 策略引擎单测（不启图、不写盘）。"""

from app.hitl.policy import HitlDecision, classify_tool_call


def test_readonly_allow_auto():
    """只读工具应自动放行。"""
    for name in ("read_file", "list_dir", "grep", "workspace_info", "semantic_search"):
        args = {} if name == "workspace_info" else {"path": "a.txt"}
        v = classify_tool_call(name, args)
        assert v.decision == HitlDecision.ALLOW_AUTO, name
    # 方案 A：普通读路径仍自动；敏感路径硬拒见 test_fs_scope
    v_read = classify_tool_call("read_file", {"path": "a.txt"})
    assert v_read.decision == HitlDecision.ALLOW_AUTO


def test_write_tools_need_approve_when_trust_off():
    """关闭工作根写信任时，写文件仍需要人工批准。"""
    v1 = classify_tool_call(
        "write_file",
        {"path": "outputs/a.txt", "content": "hi"},
        hitl_trust_workspace_writes=False,
    )
    assert v1.decision == HitlDecision.NEED_APPROVE
    assert v1.risk == "write"
    v2 = classify_tool_call(
        "str_replace",
        {"path": "x.py", "old": "a", "new": "b"},
        hitl_trust_workspace_writes=False,
    )
    assert v2.decision == HitlDecision.NEED_APPROVE


def test_shell_blacklist_hard_deny():
    """黑名单命令硬拒绝，不进入审批。"""
    v = classify_tool_call("run_shell", {"command": "rm -rf /tmp/demo"})
    assert v.decision == HitlDecision.HARD_DENY
    assert v.risk == "blocked"
    assert "blacklist" in v.reason


def test_shell_normal_need_approve_when_trust_off():
    """关闭工作根 shell 信任时，普通命令仍要批准。"""
    v = classify_tool_call(
        "run_shell",
        {"command": "python -c \"print(1)\""},
        hitl_trust_workspace_shell=False,
    )
    assert v.decision == HitlDecision.NEED_APPROVE
    assert v.risk == "shell"


def test_hitl_disabled_bypasses_all():
    """HITL_ENABLED=false 时全部自动（回滚/单测旁路）。"""
    v = classify_tool_call(
        "write_file",
        {"path": "x", "content": "y"},
        hitl_enabled=False,
    )
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_terminate_allow_auto():
    """结束工具不走审批。"""
    v = classify_tool_call("terminate", {"outcome": "success", "reason": "done"})
    assert v.decision == HitlDecision.ALLOW_AUTO


def test_unknown_tool_defaults_to_approve():
    """未知工具默认要批，避免误放行。"""
    v = classify_tool_call("mysterious_tool", {})
    assert v.decision == HitlDecision.NEED_APPROVE
