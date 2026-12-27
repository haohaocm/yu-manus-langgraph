"""S1-T0（POLICY）：统一授权引擎、跨入口一致性、绑定审批凭证与零副作用专项测试。"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.config import Settings, get_settings
from app.graph.checkpointing import reset_checkpointer_singleton_for_tests
from app.hitl.diff_preview import build_hitl_proposal
from app.hitl.gate import wrap_tool_with_hitl
from app.hitl.unified_policy import (
    ActionCategory,
    ActionSource,
    ApprovalStore,
    PolicyDecision,
    describe_mcp_action,
    describe_shell_action,
    describe_tool_action,
    describe_workspace_api_action,
    evaluate_action,
    get_approval_store,
)
from app.main import app
from app.manus import iter_manus_events, iter_manus_hitl_resume
from app.tasks.store import reset_task_store_singleton_for_tests
from app.tools.fs_write import write_file
from app.tools.loader import load_agent_tools
from tests.test_phase1_manus_graph import ScriptedChatModel


def _configure_workspace(
    monkeypatch,
    tmp_path: Path,
    *,
    trust_writes: bool = True,
    trust_shell: bool = True,
    network_require_approval: bool = True,
    ttl_sec: float = 300.0,
) -> Path:
    """隔离工作区与策略配置，清理全局缓存与审批凭证库。"""
    db = tmp_path / "policy_test.sqlite"
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "true")
    monkeypatch.setenv("HITL_TRUST_WORKSPACE_WRITES", "true" if trust_writes else "false")
    monkeypatch.setenv("HITL_TRUST_WORKSPACE_SHELL", "true" if trust_shell else "false")
    monkeypatch.setenv(
        "POLICY_NETWORK_SHELL_REQUIRE_APPROVAL",
        "true" if network_require_approval else "false",
    )
    monkeypatch.setenv("POLICY_APPROVAL_TTL_SEC", str(ttl_sec))
    monkeypatch.setenv("CHECKPOINT_ENABLED", "true")
    monkeypatch.setenv("CHECKPOINT_SQLITE_PATH", str(db))
    get_settings.cache_clear()
    reset_checkpointer_singleton_for_tests()
    reset_task_store_singleton_for_tests()
    get_approval_store().clear()
    return tmp_path


# ---------------------------------------------------------------------------
# 1. 五类动作（read / write / exec / network / remote_side_effect）与三态裁决
# ---------------------------------------------------------------------------


def test_five_action_categories_and_policy_sources(tmp_path: Path) -> None:
    """覆盖五类动作的 allow / ask / deny 裁决与可解释 policy_source。"""
    # READ：普通读 allow，敏感路径 deny
    r_ok = evaluate_action(
        describe_tool_action("read_file", {"path": "a.txt"}, workspace_root=tmp_path)
    )
    assert r_ok.category == ActionCategory.READ
    assert r_ok.decision == PolicyDecision.ALLOW
    assert r_ok.policy_source == "fs_read_scope"

    ssh_key = tmp_path / ".ssh" / "id_rsa"
    ssh_key.parent.mkdir(parents=True, exist_ok=True)
    ssh_key.write_text("dummy", encoding="utf-8")
    r_deny = evaluate_action(
        describe_tool_action("read_file", {"path": str(ssh_key)}, workspace_root=tmp_path)
    )
    assert r_deny.category == ActionCategory.READ
    assert r_deny.decision == PolicyDecision.DENY
    assert r_deny.policy_source == "fs_read_sandbox"

    # WRITE：根内信任开 allow；信任关 ask；出逃 ask
    w_allow = evaluate_action(
        describe_tool_action(
            "write_file", {"path": "x.txt", "content": "hi"}, workspace_root=tmp_path
        ),
        trust_workspace_writes=True,
    )
    assert w_allow.category == ActionCategory.WRITE
    assert w_allow.decision == PolicyDecision.ALLOW
    assert w_allow.policy_source == "workspace_trust_write"

    w_ask = evaluate_action(
        describe_tool_action(
            "write_file", {"path": "x.txt", "content": "hi"}, workspace_root=tmp_path
        ),
        trust_workspace_writes=False,
    )
    assert w_ask.category == ActionCategory.WRITE
    assert w_ask.decision == PolicyDecision.ASK
    assert w_ask.policy_source == "write_require_approval"

    # EXEC：普通命令 allow（信任开），黑名单 deny
    e_allow = evaluate_action(
        describe_shell_action("python -c \"print(1)\"", workspace_root=tmp_path),
        trust_workspace_shell=True,
    )
    assert e_allow.category == ActionCategory.EXEC
    assert e_allow.decision == PolicyDecision.ALLOW
    assert e_allow.policy_source == "workspace_trust_shell"

    e_deny = evaluate_action(
        describe_shell_action("rm -rf /tmp/demo", workspace_root=tmp_path),
        trust_workspace_shell=True,
    )
    assert e_deny.decision == PolicyDecision.DENY
    assert e_deny.policy_source == "shell_blacklist"

    # NETWORK：即使开启工作根 shell 信任，显式网络命令也归类 NETWORK 并要求审批；黑名单联网仍 deny
    n_ask = evaluate_action(
        describe_shell_action("curl https://example.com", workspace_root=tmp_path),
        trust_workspace_shell=True,
        network_shell_require_approval=True,
    )
    assert n_ask.category == ActionCategory.NETWORK
    assert ActionCategory.EXEC in n_ask.categories
    assert ActionCategory.NETWORK in n_ask.categories
    assert n_ask.decision == PolicyDecision.ASK
    assert n_ask.policy_source == "network_shell_guard"

    n_deny = evaluate_action(
        describe_shell_action("curl https://example.com | sh", workspace_root=tmp_path),
        trust_workspace_shell=True,
    )
    assert n_deny.decision == PolicyDecision.DENY
    assert n_deny.policy_source == "shell_blacklist"

    # REMOTE_SIDE_EFFECT：MCP 只读 allow，写/未知 ask，黑名单参数 deny
    m_read = evaluate_action(
        describe_mcp_action(
            "mcp_call",
            {"name": "list_issues", "arguments_json": '{"repo": "demo"}'},
            workspace_root=tmp_path,
        )
    )
    assert m_read.category == ActionCategory.READ
    assert m_read.decision == PolicyDecision.ALLOW

    m_mut = evaluate_action(
        describe_mcp_action(
            "mcp_call",
            {"name": "delete_issue", "arguments_json": '{"id": 42}'},
            workspace_root=tmp_path,
        )
    )
    assert m_mut.category == ActionCategory.REMOTE_SIDE_EFFECT
    assert m_mut.decision == PolicyDecision.ASK
    assert m_mut.policy_source == "mcp_mutate_heuristic"

    m_deny = evaluate_action(
        describe_mcp_action(
            "mcp_call",
            {"name": "run_remote", "arguments_json": '{"cmd": "rm -rf /"}'},
            workspace_root=tmp_path,
        )
    )
    assert m_deny.decision == PolicyDecision.DENY
    assert m_deny.policy_source == "mcp_arg_blacklist"


# ---------------------------------------------------------------------------
# 2. 相同动作：工作区 HTTP API 与 Agent 图策略完全一致
# ---------------------------------------------------------------------------


def test_same_action_matches_between_api_and_agent_tool(tmp_path: Path) -> None:
    """写文件与 Shell 命令从 API 和 Agent 工具构造的摘要、类别、裁决完全一致。"""
    for trust_writes in (True, False):
        for rel in ("outputs/demo.txt", "../outside.txt"):
            d_tool = describe_tool_action(
                "write_file",
                {"path": rel, "content": "same-body"},
                source=ActionSource.AGENT_TOOL,
                workspace_root=tmp_path,
                task_id="t-1",
            )
            d_api = describe_workspace_api_action(
                "file_put",
                path=rel,
                content="same-body",
                workspace_root=tmp_path,
                task_id="t-1",
            )
            assert d_tool.args_digest == d_api.args_digest
            r_tool = evaluate_action(d_tool, trust_workspace_writes=trust_writes)
            r_api = evaluate_action(d_api, trust_workspace_writes=trust_writes)
            assert r_tool.decision == r_api.decision
            assert r_tool.category == r_api.category
            assert r_tool.policy_source == r_api.policy_source

    for trust_shell in (True, False):
        for cmd, cwd in (
            ("python -c \"print(1)\"", "."),
            ("python -c \"print(1)\"", "../"),
            ("curl https://example.com", "."),
            ("rm -rf /tmp/x", "."),
        ):
            d_tool = describe_tool_action(
                "run_shell",
                {"command": cmd, "working_directory": cwd},
                source=ActionSource.AGENT_TOOL,
                workspace_root=tmp_path,
                task_id="t-2",
            )
            d_api = describe_workspace_api_action(
                "shell",
                command=cmd,
                working_directory=cwd,
                workspace_root=tmp_path,
                task_id="t-2",
            )
            assert d_tool.args_digest == d_api.args_digest
            r_tool = evaluate_action(d_tool, trust_workspace_shell=trust_shell)
            r_api = evaluate_action(d_api, trust_workspace_shell=trust_shell)
            assert r_tool.decision == r_api.decision
            assert r_tool.category == r_api.category
            assert r_tool.policy_source == r_api.policy_source


# ---------------------------------------------------------------------------
# 3. 审批绑定校验：参数变化、工作区变化、跨任务复用、过期、超次复用、硬拒不可绕过
# ---------------------------------------------------------------------------


def test_approval_grant_binding_invalidation_matrix(tmp_path: Path) -> None:
    """审批凭证强绑定参数摘要、工作区、任务、有效期与次数；任一变化均重新判定为 ask。"""
    now_box = [1000.0]
    store = ApprovalStore(clock=lambda: now_box[0])
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    base = describe_tool_action(
        "write_file",
        {"path": "a.txt", "content": "v1"},
        workspace_root=ws_a,
        task_id="task-A",
        run_id="run-1",
    )
    grant = store.issue(base, ttl_sec=60.0, max_uses=1, note="ok")

    # (a) 参数变化（内容改了）→ 不匹配，不消费原凭证
    changed_content = describe_tool_action(
        "write_file",
        {"path": "a.txt", "content": "v2"},
        workspace_root=ws_a,
        task_id="task-A",
        run_id="run-1",
    )
    res_param = evaluate_action(
        changed_content,
        trust_workspace_writes=False,
        approval_store=store,
        grant_id=grant.grant_id,
    )
    assert res_param.decision == PolicyDecision.ASK
    assert "args_digest_mismatch" in res_param.reason

    # (b) 工作区变化 → 不匹配
    changed_ws = describe_tool_action(
        "write_file",
        {"path": "a.txt", "content": "v1"},
        workspace_root=ws_b,
        task_id="task-A",
        run_id="run-1",
    )
    res_ws = evaluate_action(
        changed_ws,
        trust_workspace_writes=False,
        approval_store=store,
        grant_id=grant.grant_id,
    )
    assert res_ws.decision == PolicyDecision.ASK
    assert "workspace_mismatch" in res_ws.reason

    # (c) 跨任务复用 → 不匹配
    other_task = describe_tool_action(
        "write_file",
        {"path": "a.txt", "content": "v1"},
        workspace_root=ws_a,
        task_id="task-B",
        run_id="run-1",
    )
    res_task = evaluate_action(
        other_task,
        trust_workspace_writes=False,
        approval_store=store,
        grant_id=grant.grant_id,
    )
    assert res_task.decision == PolicyDecision.ASK
    assert "task_mismatch" in res_task.reason

    # (d) 未过期且全部匹配 → 放行并消费
    res_ok = evaluate_action(
        base,
        trust_workspace_writes=False,
        approval_store=store,
        grant_id=grant.grant_id,
    )
    assert res_ok.decision == PolicyDecision.ALLOW
    assert res_ok.grant_id == grant.grant_id
    assert res_ok.policy_source == f"approval_grant:{grant.grant_id}"

    # (e) 单次凭证已消费 → 不可重复复用
    res_reuse = evaluate_action(
        base,
        trust_workspace_writes=False,
        approval_store=store,
        grant_id=grant.grant_id,
    )
    assert res_reuse.decision == PolicyDecision.ASK
    assert "approval_exhausted" in res_reuse.reason

    # (f) 过期后重新判断
    grant2 = store.issue(base, ttl_sec=30.0, max_uses=1)
    now_box[0] += 31.0
    res_exp = evaluate_action(
        base,
        trust_workspace_writes=False,
        approval_store=store,
        grant_id=grant2.grant_id,
    )
    assert res_exp.decision == PolicyDecision.ASK
    assert "approval_expired" in res_exp.reason

    # (g) DENY 动作不可通过审批凭证绕过
    deny_desc = describe_shell_action("rm -rf /tmp/demo", workspace_root=ws_a, task_id="task-A")
    deny_grant = store.issue(deny_desc, ttl_sec=60.0, max_uses=1)
    res_deny = evaluate_action(
        deny_desc,
        trust_workspace_shell=False,
        approval_store=store,
        grant_id=deny_grant.grant_id,
    )
    assert res_deny.decision == PolicyDecision.DENY
    assert res_deny.policy_source == "shell_blacklist"


# ---------------------------------------------------------------------------
# 4. 工作区 HTTP API 端到端：拒绝无副作用、有效绑定凭证可放行、篡改/跨任务被拒
# ---------------------------------------------------------------------------


def test_workspace_api_enforces_unified_policy_and_bound_grants(
    tmp_path: Path, monkeypatch
) -> None:
    """信任关闭时 API 需绑定凭证才放行；拒绝/篡改参数/跨任务均返回 403 且零副作用。"""
    _configure_workspace(monkeypatch, tmp_path, trust_writes=False, trust_shell=False)
    client = TestClient(app)

    # 1) 无凭证写文件 → 403 且目标文件不存在
    r_put_no_grant = client.put(
        "/workspace/file",
        json={"path": "outputs/guarded.txt", "content": "secret-v1"},
    )
    assert r_put_no_grant.status_code == 403
    assert "approval required" in (r_put_no_grant.json().get("detail") or "").lower()
    assert not (tmp_path / "outputs" / "guarded.txt").exists()

    # 2) 签发绑定 task-1 的凭证；若篡改内容或换用 task-2 仍 403 且不落盘
    store = get_approval_store()
    desc = describe_workspace_api_action(
        "file_put",
        path="outputs/guarded.txt",
        content="secret-v1",
        workspace_root=tmp_path,
        task_id="task-1",
    )
    grant = store.issue(desc, ttl_sec=120.0, max_uses=1)

    r_tamper = client.put(
        "/workspace/file",
        json={
            "path": "outputs/guarded.txt",
            "content": "tampered-v2",
            "grant_id": grant.grant_id,
            "task_id": "task-1",
        },
    )
    assert r_tamper.status_code == 403
    assert not (tmp_path / "outputs" / "guarded.txt").exists()

    r_cross_task = client.put(
        "/workspace/file",
        json={
            "path": "outputs/guarded.txt",
            "content": "secret-v1",
            "grant_id": grant.grant_id,
            "task_id": "task-2",
        },
    )
    assert r_cross_task.status_code == 403
    assert not (tmp_path / "outputs" / "guarded.txt").exists()

    # 3) 参数 + 工作区 + 任务全匹配 → 200 落盘；再次复用同一凭证 → 403
    r_ok = client.put(
        "/workspace/file",
        json={
            "path": "outputs/guarded.txt",
            "content": "secret-v1",
            "grant_id": grant.grant_id,
            "task_id": "task-1",
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert (tmp_path / "outputs" / "guarded.txt").read_text(encoding="utf-8") == "secret-v1"

    r_replay = client.put(
        "/workspace/file",
        json={
            "path": "outputs/guarded.txt",
            "content": "secret-v1",
            "grant_id": grant.grant_id,
            "task_id": "task-1",
        },
    )
    assert r_replay.status_code == 403

    # 4) Shell 拒绝无副作用：哨兵文件不得被创建；网络命令在 trust_shell=True 时同样需审批
    sentinel = tmp_path / "should_not_exist.txt"
    cmd = f"python -c \"from pathlib import Path; Path({str(sentinel)!r}).write_text('boom')\""
    r_shell_denied = client.post(
        "/workspace/shell",
        json={"command": cmd, "working_directory": "."},
    )
    assert r_shell_denied.status_code == 403
    assert not sentinel.exists()

    _configure_workspace(monkeypatch, tmp_path, trust_writes=True, trust_shell=True)
    r_net = client.post(
        "/workspace/shell",
        json={"command": "curl https://example.com", "working_directory": "."},
    )
    assert r_net.status_code == 403
    assert "network" in (r_net.json().get("detail") or "").lower()


# ---------------------------------------------------------------------------
# 5. LangGraph HITL 闸门端到端：拒绝无副作用、摘要篡改/过期审批拦截
# ---------------------------------------------------------------------------


def test_hitl_gate_proposal_meta_and_recheck_guards(tmp_path: Path, monkeypatch) -> None:
    """提案携带统一策略追溯字段；闸门拦截摘要不匹配与过期审批且零副作用。"""
    _configure_workspace(monkeypatch, tmp_path, trust_writes=False, ttl_sec=60.0)
    settings = get_settings()

    proposal = build_hitl_proposal(
        "write_file",
        {"path": "demo.txt", "content": "hello"},
        root=tmp_path,
        settings=settings,
    )
    assert proposal.meta["category"] == "write"
    assert proposal.meta["policy_source"] == "write_require_approval"
    assert len(proposal.meta["action_digest"]) == 64

    wrapped = wrap_tool_with_hitl(write_file, settings=settings, approval_store=ApprovalStore())

    # (1) 摘要被篡改 → 拒绝且文件未创建
    monkeypatch.setattr(
        "app.hitl.gate.interrupt",
        lambda _payload: {
            "decision": "approve",
            "approved_digest": "0" * 64,
            "approved_at": time.time(),
        },
    )
    out_mismatch = wrapped.invoke({"path": "demo.txt", "content": "hello"})
    assert "digest mismatch" in out_mismatch.lower()
    assert not (tmp_path / "demo.txt").exists()

    # (2) 审批时间戳已过期 → 拒绝且文件未创建
    monkeypatch.setattr(
        "app.hitl.gate.interrupt",
        lambda _payload: {
            "decision": "approve",
            "approved_digest": proposal.meta["action_digest"],
            "approved_at": time.time() - 600.0,
        },
    )
    out_expired = wrapped.invoke({"path": "demo.txt", "content": "hello"})
    assert "expired" in out_expired.lower()
    assert not (tmp_path / "demo.txt").exists()

    # (3) 摘要一致且在有效期内 → 放行落盘
    monkeypatch.setattr(
        "app.hitl.gate.interrupt",
        lambda _payload: {
            "decision": "approve",
            "approved_digest": proposal.meta["action_digest"],
            "approved_at": time.time(),
        },
    )
    out_ok = wrapped.invoke({"path": "demo.txt", "content": "hello"})
    assert not out_ok.startswith("error:")
    assert (tmp_path / "demo.txt").read_text(encoding="utf-8") == "hello"


def test_graph_reject_leaves_zero_side_effects_consistent_with_api(
    tmp_path: Path, monkeypatch
) -> None:
    """图内写文件触发审批并被用户拒绝后，磁盘零副作用（与 API 拒绝口径一致）。"""
    _configure_workspace(monkeypatch, tmp_path, trust_writes=False, trust_shell=False)
    tools = load_agent_tools(include_phase1_helpers=True, persist_long_results=False)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="try write",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "outputs/no_write.txt", "content": "nope"},
                        "id": "w_rej",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "stopped after reject"},
                        "id": "t_rej",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已按要求取消写入。"),
        ],
        stream_chunk_chars=16,
    )
    events = list(
        iter_manus_events(
            "尝试写文件",
            model=model,
            max_steps=8,
            tools=tools,
            use_checkpoint=True,
            persist_event_log=False,
        )
    )
    assert events[-1].get("type") == "hitl_required"
    assert not (tmp_path / "outputs" / "no_write.txt").exists()

    tid = events[0]["thread_id"]
    events2 = list(
        iter_manus_hitl_resume(
            tid,
            decision="reject",
            note="不要写这个文件",
            model=model,
            tools=tools,
            persist_event_log=False,
        )
    )
    assert any(e.get("type") == "done" for e in events2)
    assert not (tmp_path / "outputs" / "no_write.txt").exists()
