"""
S3-T4（WS-GC）：受管隔离工作区副本生命周期预览与安全清理。

安全规则：
1. **仅针对系统登记副本**：扫描 ``runs/`` 下不在登记表中的未知目录时，一律归入 ``unknown_dirs``
   并原样保留，绝不删除未知或人工创建的目录。
2. **保护四类不可回收副本**：
   - 活动任务（``status == active``）；
   - 待审批任务（``pending_approval == True``）；
   - 含未导出成果（``has_unexported_artifacts == True``）；
   - 尚未完成审查（``review_status == unreviewed``）；
   - 未超过保留期限（``now - last_accessed_at < ttl_sec``）。
3. **先预览后清理**：``preview_workspace_gc`` 与 ``execute_workspace_gc`` 共用同一判定逻辑，
   保证预览命中集合与实际清理集合完全一致。
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

from app.workspaces.isolation import (
    ReviewStatus,
    WorkspaceRunManager,
    WorkspaceRunRecord,
    WorkspaceStatus,
)


@dataclass(frozen=True)
class GcCandidate:
    """单个受管工作区副本在 GC 评估中的判定结果。"""

    workspace_id: str
    run_id: str
    owner_id: str
    isolated_root: str
    eligible: bool
    reason: str
    age_sec: float
    ttl_sec: float
    status: str
    review_status: str
    pending_approval: bool
    has_unexported_artifacts: bool

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 字典。"""
        return asdict(self)


@dataclass
class GcReport:
    """GC 预览或执行报告。"""

    dry_run: bool
    evaluated_at: float
    eligible: list[GcCandidate] = field(default_factory=list)
    retained: list[GcCandidate] = field(default_factory=list)
    cleaned_ids: list[str] = field(default_factory=list)
    unknown_dirs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 API 字典。"""
        return {
            "dry_run": self.dry_run,
            "evaluated_at": self.evaluated_at,
            "eligible": [c.to_dict() for c in self.eligible],
            "retained": [c.to_dict() for c in self.retained],
            "cleaned_ids": list(self.cleaned_ids),
            "unknown_dirs": list(self.unknown_dirs),
            "summary": {
                "eligible_count": len(self.eligible),
                "retained_count": len(self.retained),
                "cleaned_count": len(self.cleaned_ids),
                "unknown_dir_count": len(self.unknown_dirs),
            },
        }


def _evaluate_record(rec: WorkspaceRunRecord, now: float) -> GcCandidate:
    """依据保护规则评估单个受管副本是否可回收。"""
    age = max(0.0, float(now) - float(rec.last_accessed_at))
    ttl = max(0.0, float(rec.ttl_sec))

    retain_reason: str | None = None
    if rec.status == WorkspaceStatus.ACTIVE:
        retain_reason = "active_run"
    elif rec.pending_approval:
        retain_reason = "pending_approval"
    elif rec.has_unexported_artifacts:
        retain_reason = "unexported_artifacts"
    elif rec.review_status == ReviewStatus.UNREVIEWED:
        retain_reason = "unreviewed_changes"
    elif age < ttl:
        retain_reason = "within_retention_ttl"

    return GcCandidate(
        workspace_id=rec.workspace_id,
        run_id=rec.run_id,
        owner_id=rec.owner_id,
        isolated_root=rec.isolated_root,
        eligible=(retain_reason is None),
        reason="expired_and_reclaimable" if retain_reason is None else retain_reason,
        age_sec=round(age, 3),
        ttl_sec=ttl,
        status=rec.status.value,
        review_status=rec.review_status.value,
        pending_approval=rec.pending_approval,
        has_unexported_artifacts=rec.has_unexported_artifacts,
    )


def _find_unknown_run_dirs(manager: WorkspaceRunManager) -> list[str]:
    """扫描 ``runs/`` 下未被系统登记的未知目录（仅展示，绝不清理）。"""
    registered = {r.workspace_id for r in manager.list_records(include_cleaned=True)}
    unknown: list[str] = []
    if manager.runs_dir.is_dir():
        for child in sorted(manager.runs_dir.iterdir()):
            if child.name not in registered:
                unknown.append(str(child.resolve()))
    return unknown


def preview_workspace_gc(
    manager: WorkspaceRunManager,
    *,
    now: float | None = None,
) -> GcReport:
    """
    预演工作区副本清理清单（不删除任何文件）。

    返回 ``eligible``（可清理）、``retained``（因活动/待审/未导出/未过期而保留）
    与 ``unknown_dirs``（未登记目录，始终不触碰）。
    """
    ts = float(now if now is not None else time.time())
    eligible: list[GcCandidate] = []
    retained: list[GcCandidate] = []
    for rec in manager.list_records(include_cleaned=False):
        cand = _evaluate_record(rec, ts)
        if cand.eligible:
            eligible.append(cand)
        else:
            retained.append(cand)
    return GcReport(
        dry_run=True,
        evaluated_at=ts,
        eligible=eligible,
        retained=retained,
        cleaned_ids=[],
        unknown_dirs=_find_unknown_run_dirs(manager),
    )


def execute_workspace_gc(
    manager: WorkspaceRunManager,
    *,
    now: float | None = None,
    only_ids: Sequence[str] | None = None,
) -> GcReport:
    """
    按与预览完全一致的规则执行工作区副本清理。

    - 仅清理系统登记且满足过期+无保护标记的副本；
    - 可通过 ``only_ids`` 进一步缩小清理范围（不会强删受保护或未过期副本）；
    - 未知目录始终保留。
    """
    preview = preview_workspace_gc(manager, now=now)
    allow_set = set(only_ids) if only_ids is not None else None
    cleaned: list[str] = []

    for cand in preview.eligible:
        if allow_set is not None and cand.workspace_id not in allow_set:
            continue
        if manager.remove_workspace_files(cand.workspace_id):
            cleaned.append(cand.workspace_id)

    return GcReport(
        dry_run=False,
        evaluated_at=preview.evaluated_at,
        eligible=preview.eligible,
        retained=preview.retained,
        cleaned_ids=cleaned,
        unknown_dirs=preview.unknown_dirs,
    )
