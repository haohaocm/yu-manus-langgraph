"""S3-T3（WS-APPLY）单测：双任务同文件审查冲突、接受 A 拒绝 B、中断恢复、部分接受验证失效与手改撤销保护。"""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import Settings
from app.tools.fs_write import write_text_safe
from app.workspaces.apply_revert import (
    apply_workspace_changes,
    recover_interrupted_apply,
    reject_workspace_changes,
    reverify_applied_workspace,
    revert_apply_batch,
)
from app.workspaces.isolation import ReviewStatus, WorkspaceRunManager


def test_two_runs_same_file_accept_a_reject_b_and_conflict_three_way(
    tmp_path: Path,
) -> None:
    """
    S3 阶段核心验收：
    两个任务同时改同一文件可分别审查；接受 A 拒绝 B，B 与用户原修改均互不污染；
    再对同基线 B 尝试应用时触发三方冲突并停止自动应用，撤销 A 精准还原原文件。
    """
    main_ws = tmp_path / "main_ws"
    main_ws.mkdir()
    (main_ws / "shared.py").write_text("VAL = 'user_orig'\n", encoding="utf-8", newline="\n")
    (main_ws / "only_b.py").write_text("B = 'orig_b'\n", encoding="utf-8", newline="\n")

    mgr = WorkspaceRunManager(storage_root=tmp_path / "store")
    rec_a = mgr.create_run_workspace(main_ws, run_id="task_A")
    rec_b = mgr.create_run_workspace(main_ws, run_id="task_B")
    s = Settings(write_backup=False)

    with mgr.scoped_run_workspace(rec_a):
        write_text_safe("shared.py", "VAL = 'from_A'\n", settings=s)
    with mgr.scoped_run_workspace(rec_b):
        write_text_safe("shared.py", "VAL = 'from_B'\n", settings=s)
        write_text_safe("only_b.py", "B = 'modified_by_B'\n", settings=s)

    # 接受 A
    res_a = apply_workspace_changes(mgr, rec_a.workspace_id, settings=s)
    assert res_a.ok is True
    assert res_a.batch_id is not None
    assert (main_ws / "shared.py").read_text(encoding="utf-8") == "VAL = 'from_A'\n"
    assert (main_ws / "only_b.py").read_text(encoding="utf-8") == "B = 'orig_b'\n"

    # 若尝试应用 B 的全部改动，shared.py 已相对 B 的基线变化 → 输出三方差异并中止（only_b.py 也不被写）
    res_b_conflict = apply_workspace_changes(mgr, rec_b.workspace_id, settings=s)
    assert res_b_conflict.ok is False
    assert res_b_conflict.status == "conflict"
    assert len(res_b_conflict.conflicts) == 1
    c = res_b_conflict.conflicts[0]
    assert c.rel_path == "shared.py"
    assert "<<<<<<< CURRENT" in c.three_way_preview
    assert "||||||| BASE" in c.three_way_preview
    assert ">>>>>>> TASK:task_B" in c.three_way_preview
    assert (main_ws / "only_b.py").read_text(encoding="utf-8") == "B = 'orig_b'\n"

    # 拒绝 B：B 副本仍保留，主工作区不变
    reject_workspace_changes(mgr, rec_b.workspace_id)
    assert mgr.get(rec_b.workspace_id).review_status == ReviewStatus.REJECTED
    assert (main_ws / "shared.py").read_text(encoding="utf-8") == "VAL = 'from_A'\n"

    # 撤销 A：无损还原到用户原始修改
    rev_a = revert_apply_batch(mgr, res_a.batch_id, settings=s)
    assert rev_a.ok is True
    assert (main_ws / "shared.py").read_text(encoding="utf-8") == "VAL = 'user_orig'\n"
    assert (main_ws / "only_b.py").read_text(encoding="utf-8") == "B = 'orig_b'\n"


def test_interrupted_apply_recovery_rolls_back_cleanly(tmp_path: Path) -> None:
    """模拟应用第 2 个文件时中途中断，调用恢复接口可将第 1 个文件无损回滚。"""
    main_ws = tmp_path / "main_int"
    main_ws.mkdir()
    (main_ws / "f1.py").write_text("F1 = 1\n", encoding="utf-8", newline="\n")
    (main_ws / "f2.py").write_text("F2 = 2\n", encoding="utf-8", newline="\n")

    mgr = WorkspaceRunManager(storage_root=tmp_path / "store_int")
    rec = mgr.create_run_workspace(main_ws, run_id="task_interrupt")
    s = Settings(write_backup=False)
    with mgr.scoped_run_workspace(rec):
        write_text_safe("f1.py", "F1 = 100\n", settings=s)
        write_text_safe("f2.py", "F2 = 200\n", settings=s)

    def _boom_on_second(idx: int, _item) -> None:
        if idx == 1:
            raise RuntimeError("simulated power loss")

    res = apply_workspace_changes(
        mgr, rec.workspace_id, settings=s, fault_injector=_boom_on_second
    )
    assert res.ok is False
    assert res.status == "interrupted"
    assert res.batch_id is not None
    # 第 1 个已写入、第 2 个未写
    assert (main_ws / "f1.py").read_text(encoding="utf-8") == "F1 = 100\n"
    assert (main_ws / "f2.py").read_text(encoding="utf-8") == "F2 = 2\n"

    # 从持久化事务日志恢复回滚
    recov = recover_interrupted_apply(mgr, res.batch_id, settings=s)
    assert recov.ok is True
    assert recov.status == "recovered_rollback"
    assert (main_ws / "f1.py").read_text(encoding="utf-8") == "F1 = 1\n"
    assert (main_ws / "f2.py").read_text(encoding="utf-8") == "F2 = 2\n"


def test_partial_apply_invalidates_verification_reverify_and_revert_conflict_on_manual_edit(
    tmp_path: Path,
) -> None:
    """部分接受使原验证失效、最终选中版本重新测试转 verified；用户随后手改时撤销提示冲突不覆盖。"""
    main_ws = tmp_path / "main_part"
    main_ws.mkdir()
    (main_ws / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8", newline="\n")
    (main_ws / "extra.py").write_text("EXTRA = 0\n", encoding="utf-8", newline="\n")
    (main_ws / "test_calc.py").write_text(
        "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
        newline="\n",
    )

    mgr = WorkspaceRunManager(storage_root=tmp_path / "store_part")
    rec = mgr.create_run_workspace(main_ws, run_id="task_partial")
    mgr.update_record(rec.workspace_id, verification_state="verified", verification_reason="all passed in run")
    s = Settings(write_backup=False)
    with mgr.scoped_run_workspace(rec):
        write_text_safe("calc.py", "def add(a, b):\n    return a + b\n", settings=s)
        write_text_safe("extra.py", "EXTRA = 999\n", settings=s)

    # 仅接受 calc.py，拒绝 extra.py → 原 verified 必须失效
    res = apply_workspace_changes(
        mgr, rec.workspace_id, selected_paths=["calc.py"], settings=s
    )
    assert res.ok is True
    assert res.partial_apply is True
    assert res.verification_invalidated is True
    assert res.verification_state == "unverified"
    assert mgr.get(rec.workspace_id).verification_state == "unverified"
    assert (main_ws / "extra.py").read_text(encoding="utf-8") == "EXTRA = 0\n"

    # 对最终选中版本重新运行 pytest → 恢复为 verified
    reverify = reverify_applied_workspace(
        mgr,
        rec.workspace_id,
        f'"{sys.executable}" -m pytest test_calc.py -q',
        settings=s,
    )
    assert reverify.ok is True
    assert reverify.verification_state == "verified"
    assert mgr.get(rec.workspace_id).verification_state == "verified"

    # 用户随后手工修改了 calc.py → 撤销必须提示冲突并完整保留用户手改
    manual_text = "def add(a, b):\n    # manual tweak\n    return a + b\n"
    (main_ws / "calc.py").write_text(manual_text, encoding="utf-8", newline="\n")
    rev = revert_apply_batch(mgr, res.batch_id, settings=s)
    assert rev.ok is False
    assert rev.status == "conflict"
    assert len(rev.conflicts) == 1
    assert rev.conflicts[0].rel_path == "calc.py"
    assert (main_ws / "calc.py").read_text(encoding="utf-8") == manual_text
