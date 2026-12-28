"""S4-T2（RUN-RECOVER）单测：四类强制停止恢复（执行前、写后回执前、审批等待、取消后及未知远程调用）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.runtime.side_effects import SideEffectStore


def test_crash_before_write_and_after_write_before_receipt_zero_duplicate_append(
    tmp_path: Path,
) -> None:
    """
    场景 1（执行前停止）：安全执行一次；
    场景 2（写后回执前停止）：重启后对账磁盘摘要自动认领为 executed，绝不重复追加。
    """
    db = tmp_path / "recover.sqlite"
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "log.txt").write_text("HEADER\n", encoding="utf-8", newline="\n")

    # 1) 执行前崩溃
    store1 = SideEffectStore(db_path=db)
    with pytest.raises(RuntimeError, match="before write"):
        store1.execute_file_append_idempotent(
            op_id="op_write_1",
            run_id="run_w",
            workspace_root=ws,
            rel_path="log.txt",
            append_text="LINE_1\n",
            crash_before_write=True,
        )
    store1.close()

    # 重启进程（新建实例）：对账确认文件仍在 pre 状态，可安全重试一次
    store2 = SideEffectStore(db_path=db)
    plan1 = store2.reconcile_on_restart("run_w", workspace_root=ws)
    assert plan1.resume_action == "resume"
    assert "op_write_1" in plan1.safe_to_retry_ops
    assert (ws / "log.txt").read_text(encoding="utf-8") == "HEADER\n"

    # 2) 重试时模拟“写后回执前崩溃”（磁盘已经写入 LINE_1，但数据库未记 executed）
    with pytest.raises(RuntimeError, match="before receipt"):
        store2.execute_file_append_idempotent(
            op_id="op_write_1",
            run_id="run_w",
            workspace_root=ws,
            rel_path="log.txt",
            append_text="LINE_1\n",
            crash_before_receipt=True,
        )
    store2.close()
    assert (ws / "log.txt").read_text(encoding="utf-8") == "HEADER\nLINE_1\n"

    # 再次重启对账：自动识别已写入，再调用同 op_id 零重复追加
    store3 = SideEffectStore(db_path=db)
    try:
        plan2 = store3.reconcile_on_restart("run_w", workspace_root=ws)
        assert plan2.resume_action == "resume"
        assert "op_write_1" in plan2.already_applied_ops
        assert plan2.safe_to_retry_ops == []

        rec = store3.execute_file_append_idempotent(
            op_id="op_write_1",
            run_id="run_w",
            workspace_root=ws,
            rel_path="log.txt",
            append_text="LINE_1\n",
        )
        assert rec.status == "executed"
        assert (ws / "log.txt").read_text(encoding="utf-8") == "HEADER\nLINE_1\n"
    finally:
        store3.close()


def test_remote_call_uncertain_no_duplicate_approval_waiting_and_cancelled_not_restarted(
    tmp_path: Path,
) -> None:
    """
    场景 3（远程调用回执前停止）：绝不重复调用外部接口，标记 uncertain 转人工确认；
    场景 4（审批等待停止）：重启后完整找回 waiting 审批；
    场景 5（取消后停止）：重启后强制 do_not_restart 绝不重启已取消任务。
    """
    db = tmp_path / "recover2.sqlite"
    remote_calls = {"n": 0}

    def _remote_api() -> str:
        remote_calls["n"] += 1
        return "ticket-42"

    # 远程调用后、回执落盘前崩溃
    s1 = SideEffectStore(db_path=db)
    with pytest.raises(RuntimeError, match="before receipt"):
        s1.execute_remote_idempotent(
            op_id="op_mcp_create_issue",
            run_id="run_remote",
            remote_fn=_remote_api,
            intent={"tool": "create_issue", "title": "bug"},
            crash_before_receipt=True,
        )
    # 审批等待与已取消任务分别持久化
    s1.upsert_approval(
        "appr_1",
        run_id="run_wait_appr",
        thread_id="t_appr",
        action_digest="deadbeef",
        status="waiting",
        payload={"tool": "run_shell", "command": "rm -rf build"},
    )
    s1.persist_cancellation("run_cancelled", thread_id="t_cancel", reason="user clicked stop")
    s1.close()
    assert remote_calls["n"] == 1

    # 模拟进程重启
    s2 = SideEffectStore(db_path=db)
    try:
        # 1) 未知远程结果：必须人工确认，且尝试自动重跑被硬拒（远程计数仍为 1）
        p_remote = s2.reconcile_on_restart("run_remote")
        assert p_remote.resume_action == "confirm_uncertain_effects"
        assert "op_mcp_create_issue" in p_remote.uncertain_ops
        with pytest.raises(RuntimeError, match="refusing automatic duplicate call"):
            s2.execute_remote_idempotent(
                op_id="op_mcp_create_issue",
                run_id="run_remote",
                remote_fn=_remote_api,
                intent={"tool": "create_issue", "title": "bug"},
            )
        assert remote_calls["n"] == 1

        # 2) 审批等待恢复
        p_appr = s2.reconcile_on_restart("run_wait_appr")
        assert p_appr.resume_action == "wait_approval"
        assert len(p_appr.pending_approvals) == 1
        assert p_appr.pending_approvals[0]["approval_id"] == "appr_1"

        # 3) 已取消任务绝不重启
        p_cancel = s2.reconcile_on_restart("run_cancelled")
        assert p_cancel.resume_action == "do_not_restart"
        assert p_cancel.cancelled is True
    finally:
        s2.close()
