"""S3-T4（WS-GC）及 S3 变更审查 HTTP API / 前端钩子验收单测。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.workspaces.isolation import (
    ReviewStatus,
    WorkspaceRunManager,
    WorkspaceStatus,
    reset_workspace_manager,
)
from app.workspaces.lifecycle import execute_workspace_gc, preview_workspace_gc


def test_workspace_gc_preview_and_execute_exact_match_and_protects_unknown_dirs(
    tmp_path: Path,
) -> None:
    """
    构造过期可回收、未过期、活动、待审批、含未导出成果、未审查及未知目录，
    验证预览与实际清理严格一致，仅清理过期且可回收的已登记副本，其余全部保留。
    """
    src = tmp_path / "src_repo"
    src.mkdir()
    (src / "main.py").write_text("print(1)\n", encoding="utf-8", newline="\n")

    store = tmp_path / "gc_store"
    mgr = WorkspaceRunManager(storage_root=store)
    t0 = 1_700_000_000.0
    t_now = t0 + 10_000.0  # 相对 t0 过去 10000 秒

    # 1) 过期且已完成审查、无未导出成果 → 唯一应被回收
    rec_expired = mgr.create_run_workspace(src, run_id="r_expired", ttl_sec=3600, now=t0)
    mgr.update_record(
        rec_expired.workspace_id,
        status=WorkspaceStatus.COMPLETED,
        review_status=ReviewStatus.APPLIED,
        has_unexported_artifacts=False,
        pending_approval=False,
        last_accessed_at=t0,
    )

    # 2) 活动任务（即使很久前访问）→ 必须保留
    rec_active = mgr.create_run_workspace(src, run_id="r_active", ttl_sec=60, now=t0)
    mgr.update_record(
        rec_active.workspace_id,
        status=WorkspaceStatus.ACTIVE,
        review_status=ReviewStatus.APPLIED,
        has_unexported_artifacts=False,
        last_accessed_at=t0,
    )

    # 3) 待审批任务 → 必须保留
    rec_pending = mgr.create_run_workspace(src, run_id="r_pending", ttl_sec=60, now=t0)
    mgr.update_record(
        rec_pending.workspace_id,
        status=WorkspaceStatus.COMPLETED,
        review_status=ReviewStatus.APPLIED,
        has_unexported_artifacts=False,
        pending_approval=True,
        last_accessed_at=t0,
    )

    # 4) 含未导出成果 → 必须保留
    rec_unexported = mgr.create_run_workspace(src, run_id="r_unexported", ttl_sec=60, now=t0)
    mgr.update_record(
        rec_unexported.workspace_id,
        status=WorkspaceStatus.COMPLETED,
        review_status=ReviewStatus.REJECTED,
        has_unexported_artifacts=True,
        last_accessed_at=t0,
    )

    # 5) 尚未审查 → 必须保留
    rec_unreviewed = mgr.create_run_workspace(src, run_id="r_unreviewed", ttl_sec=60, now=t0)
    mgr.update_record(
        rec_unreviewed.workspace_id,
        status=WorkspaceStatus.COMPLETED,
        review_status=ReviewStatus.UNREVIEWED,
        has_unexported_artifacts=False,
        last_accessed_at=t0,
    )

    # 6) 未过期 → 必须保留
    rec_fresh = mgr.create_run_workspace(src, run_id="r_fresh", ttl_sec=86400, now=t0)
    mgr.update_record(
        rec_fresh.workspace_id,
        status=WorkspaceStatus.COMPLETED,
        review_status=ReviewStatus.REJECTED,
        has_unexported_artifacts=False,
        last_accessed_at=t_now - 100,
    )

    # 7) 未知未登记目录 → 绝不可删除
    unknown_dir = mgr.runs_dir / "user_manual_backup"
    unknown_dir.mkdir()
    (unknown_dir / "precious.txt").write_text("keep forever", encoding="utf-8")

    # 预演：只命中 rec_expired
    preview = preview_workspace_gc(mgr, now=t_now)
    assert [c.workspace_id for c in preview.eligible] == [rec_expired.workspace_id]
    retained_reasons = {c.workspace_id: c.reason for c in preview.retained}
    assert retained_reasons[rec_active.workspace_id] == "active_run"
    assert retained_reasons[rec_pending.workspace_id] == "pending_approval"
    assert retained_reasons[rec_unexported.workspace_id] == "unexported_artifacts"
    assert retained_reasons[rec_unreviewed.workspace_id] == "unreviewed_changes"
    assert retained_reasons[rec_fresh.workspace_id] == "within_retention_ttl"
    assert str(unknown_dir.resolve()) in preview.unknown_dirs
    # 预览零删除
    assert Path(rec_expired.isolated_root).is_dir()

    # 实际执行：与预览完全一致
    executed = execute_workspace_gc(mgr, now=t_now)
    assert executed.cleaned_ids == [rec_expired.workspace_id]
    assert not (mgr.runs_dir / rec_expired.workspace_id).exists()

    # 所有受保护副本与未知目录完好无损
    for keep in (rec_active, rec_pending, rec_unexported, rec_unreviewed, rec_fresh):
        assert Path(keep.isolated_root).is_dir()
    assert (unknown_dir / "precious.txt").read_text(encoding="utf-8") == "keep forever"


def test_workspace_review_http_api_end_to_end_and_frontend_hooks(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """端到端验证 /workspace/runs 创建、diff、export、apply、409冲突、revert 与 GC 预览 API。"""
    main_ws = tmp_path / "api_main"
    main_ws.mkdir()
    (main_ws / "hello.py").write_text("MSG = 'base'\n", encoding="utf-8", newline="\n")
    store_dir = tmp_path / "api_ws_store"

    monkeypatch.setenv("WORKSPACE_ROOT", str(main_ws))
    monkeypatch.setenv("WORKSPACE_STORAGE_DIR", str(store_dir))
    monkeypatch.setenv("INGRESS_API_KEY", "")
    get_settings.cache_clear()
    reset_workspace_manager()

    try:
        client = TestClient(app)

        # 1) 创建两个隔离任务
        r1 = client.post("/workspace/runs", json={"run_id": "api_run_1", "ttl_sec": 0})
        assert r1.status_code == 200
        ws1 = r1.json()["workspace"]
        r2 = client.post("/workspace/runs", json={"run_id": "api_run_2", "ttl_sec": 3600})
        assert r2.status_code == 200
        ws2 = r2.json()["workspace"]

        # 2) 在各自隔离根修改同一文件
        (Path(ws1["isolated_root"]) / "hello.py").write_text("MSG = 'from_1'\n", encoding="utf-8", newline="\n")
        (Path(ws2["isolated_root"]) / "hello.py").write_text("MSG = 'from_2'\n", encoding="utf-8", newline="\n")

        # 3) 查看 diff 并导出补丁包
        d1 = client.get(f"/workspace/runs/{ws1['workspace_id']}/diff")
        assert d1.status_code == 200
        assert d1.json()["diff"]["summary"]["modified"] == 1

        exp1 = client.post(f"/workspace/runs/{ws1['workspace_id']}/export", json={})
        assert exp1.status_code == 200
        assert exp1.json()["bundle"]["selected_paths"] == ["hello.py"]

        # 4) 应用 ws1 成功；再应用 ws2 触发 409 三方冲突
        ap1 = client.post(f"/workspace/runs/{ws1['workspace_id']}/apply", json={})
        assert ap1.status_code == 200
        batch1 = ap1.json()["batch_id"]
        assert (main_ws / "hello.py").read_text(encoding="utf-8") == "MSG = 'from_1'\n"

        ap2 = client.post(f"/workspace/runs/{ws2['workspace_id']}/apply", json={})
        assert ap2.status_code == 409
        assert len(ap2.json()["detail"]["conflicts"]) == 1

        # 5) 撤销 ws1 还原主工作区
        rv1 = client.post(
            f"/workspace/runs/{ws1['workspace_id']}/revert",
            json={"batch_id": batch1},
        )
        assert rv1.status_code == 200
        assert (main_ws / "hello.py").read_text(encoding="utf-8") == "MSG = 'base'\n"

        # 6) GC 预览 + 执行（ws1 ttl=0 且已审查导出 → 可回收；ws2 未审查 → 保留）
        gc_pre = client.get("/workspace/gc/preview")
        assert gc_pre.status_code == 200
        assert [x["workspace_id"] for x in gc_pre.json()["gc"]["eligible"]] == [ws1["workspace_id"]]

        gc_run = client.post("/workspace/gc/run", json={})
        assert gc_run.status_code == 200
        assert gc_run.json()["gc"]["cleaned_ids"] == [ws1["workspace_id"]]

        # 7) 核对前端审查入口钩子存在
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "chat" / "index.html").read_text(encoding="utf-8")
        js = (Path(__file__).resolve().parents[1] / "app" / "static" / "chat" / "chat.js").read_text(encoding="utf-8")
        assert "btnReviewToggle" in html and "reviewPanel" in html
        assert "/workspace/runs" in js and "/workspace/gc/preview" in js
    finally:
        reset_workspace_manager()
        get_settings.cache_clear()
