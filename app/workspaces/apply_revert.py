"""
S3-T3（WS-APPLY）：按文件预检应用、三方冲突差异、中断恢复、部分接受验证失效与安全撤销。

关键安全保证：
1. **预检与三方冲突**：对每个选中文件比对主工作区当前摘要与基线摘要；只要任一文件不匹配，
   即生成三方差异（``base`` / ``current`` / ``task``）并中止整批应用，主工作区零改动。
2. **备份、逆向补丁与中断恢复**：预检通过后先将全部待改文件原始字节备份并落盘 ``ApplyJournal``
   （状态 ``in_progress``）与逆向补丁；若应用过程中途中断，``recover_interrupted_apply`` 可依据
   journal 与备份把已写入文件无损回滚回应用前状态。
3. **部分接受使原验证失效**：若仅选择部分变更文件，自动标记 ``verification_invalidated=True``
   并将验证状态降级为 ``unverified``，提供 ``reverify_applied_workspace`` 对最终选中版本重测。
4. **安全撤销**：撤销前再次比对主工作区当前摘要与应用写入后的 ``applied_sha256``；
   一旦用户随后手改了该文件，拒绝静默覆盖并返回明确冲突信息。
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from app.config import Settings, get_settings
from app.execution import ExecutionLimits, ExecutionRequest, execute_command
from app.tools.path_lock import locked_write
from app.workspaces.baseline import is_binary_bytes, sha256_bytes
from app.workspaces.diff_review import (
    FileChangeKind,
    FileDiffItem,
    build_workspace_diff,
)
from app.workspaces.isolation import (
    ReviewStatus,
    WorkspaceRunManager,
    WorkspaceStatus,
)


@dataclass
class ThreeWayConflict:
    """应用或撤销前发现的文件级冲突与三方差异视图。"""

    rel_path: str
    reason: str
    base_sha256: str | None
    current_sha256: str | None
    incoming_sha256: str | None
    is_binary: bool = False
    base_text: str | None = None
    current_text: str | None = None
    incoming_text: str | None = None
    three_way_preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 字典。"""
        return asdict(self)


@dataclass
class ReversePatchEntry:
    """单个文件应用记录及其逆向恢复所需信息（同时记录备份路径与应用后摘要）。"""

    rel_path: str
    change_kind: str
    old_path: str | None = None
    base_sha256: str | None = None
    applied_sha256: str | None = None
    backup_file: str | None = None  # 应用前主工作区 rel_path 的原始字节备份文件
    old_backup_file: str | None = None  # 重命名场景下主工作区 old_path 的原始字节备份
    existed_before: bool = False
    old_existed_before: bool = False
    written: bool = False

    def to_dict(self) -> dict[str, Any]:
        """序列化单条目。"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReversePatchEntry:
        """从字典恢复单条目。"""
        return cls(
            rel_path=str(data["rel_path"]),
            change_kind=str(data["change_kind"]),
            old_path=data.get("old_path"),
            base_sha256=data.get("base_sha256"),
            applied_sha256=data.get("applied_sha256"),
            backup_file=data.get("backup_file"),
            old_backup_file=data.get("old_backup_file"),
            existed_before=bool(data.get("existed_before", False)),
            old_existed_before=bool(data.get("old_existed_before", False)),
            written=bool(data.get("written", False)),
        )


@dataclass
class ApplyBatchJournal:
    """分批应用的持久化事务日志与逆向补丁。"""

    batch_id: str
    workspace_id: str
    run_id: str
    source_root: str
    status: str  # prechecked | in_progress | applied | recovered_rollback | reverted
    created_at: str
    selected_paths: list[str]
    all_changed_paths: list[str]
    partial_apply: bool
    verification_state_before: str
    verification_state_after: str
    verification_invalidated: bool
    backup_dir: str
    entries: list[ReversePatchEntry] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化事务日志。"""
        return {
            "batch_id": self.batch_id,
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "source_root": self.source_root,
            "status": self.status,
            "created_at": self.created_at,
            "selected_paths": list(self.selected_paths),
            "all_changed_paths": list(self.all_changed_paths),
            "partial_apply": self.partial_apply,
            "verification_state_before": self.verification_state_before,
            "verification_state_after": self.verification_state_after,
            "verification_invalidated": self.verification_invalidated,
            "backup_dir": self.backup_dir,
            "entries": [e.to_dict() for e in self.entries],
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApplyBatchJournal:
        """从落盘 JSON 恢复事务日志。"""
        return cls(
            batch_id=str(data["batch_id"]),
            workspace_id=str(data["workspace_id"]),
            run_id=str(data["run_id"]),
            source_root=str(data["source_root"]),
            status=str(data["status"]),
            created_at=str(data["created_at"]),
            selected_paths=list(data.get("selected_paths") or []),
            all_changed_paths=list(data.get("all_changed_paths") or []),
            partial_apply=bool(data.get("partial_apply", False)),
            verification_state_before=str(data.get("verification_state_before", "unverified")),
            verification_state_after=str(data.get("verification_state_after", "unverified")),
            verification_invalidated=bool(data.get("verification_invalidated", False)),
            backup_dir=str(data["backup_dir"]),
            entries=[ReversePatchEntry.from_dict(x) for x in (data.get("entries") or [])],
            error=data.get("error"),
        )


@dataclass
class ApplyResult:
    """一次分批应用的结果（成功、冲突中止或中断异常）。"""

    ok: bool
    status: str  # applied | conflict | empty | interrupted
    batch_id: str | None = None
    applied_paths: list[str] = field(default_factory=list)
    conflicts: list[ThreeWayConflict] = field(default_factory=list)
    partial_apply: bool = False
    verification_state: str = "unverified"
    verification_invalidated: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为 API 字典。"""
        return {
            "ok": self.ok,
            "status": self.status,
            "batch_id": self.batch_id,
            "applied_paths": list(self.applied_paths),
            "conflicts": [c.to_dict() for c in self.conflicts],
            "partial_apply": self.partial_apply,
            "verification_state": self.verification_state,
            "verification_invalidated": self.verification_invalidated,
            "reason": self.reason,
        }


@dataclass
class RevertResult:
    """一次撤销或中断回滚的结果。"""

    ok: bool
    status: str  # reverted | recovered_rollback | conflict | not_found
    batch_id: str
    reverted_paths: list[str] = field(default_factory=list)
    conflicts: list[ThreeWayConflict] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化为 API 字典。"""
        return {
            "ok": self.ok,
            "status": self.status,
            "batch_id": self.batch_id,
            "reverted_paths": list(self.reverted_paths),
            "conflicts": [c.to_dict() for c in self.conflicts],
            "reason": self.reason,
        }


@dataclass
class ReverifyResult:
    """对最终选中已应用版本重新运行测试后的验证结论。"""

    ok: bool
    verification_state: str  # verified | failed
    exit_code: int
    command: str
    stdout: str
    stderr: str
    reason: str = ""


def _read_optional(path: Path) -> bytes | None:
    """安全读取文件字节；不存在时返回 None。"""
    if not path.is_file():
        return None
    return path.read_bytes()


def _build_three_way_conflict(
    *,
    rel_path: str,
    reason: str,
    base_bytes: bytes | None,
    current_bytes: bytes | None,
    incoming_bytes: bytes | None,
    incoming_label: str,
) -> ThreeWayConflict:
    """构造带三方标记（base / current / incoming）的冲突对象。"""
    base_sha = sha256_bytes(base_bytes) if base_bytes is not None else None
    cur_sha = sha256_bytes(current_bytes) if current_bytes is not None else None
    inc_sha = sha256_bytes(incoming_bytes) if incoming_bytes is not None else None

    any_bin = any(
        b is not None and is_binary_bytes(b)
        for b in (base_bytes, current_bytes, incoming_bytes)
    )
    if any_bin:
        preview = (
            f"Binary 3-way conflict on {rel_path}: "
            f"base={base_sha[:12] if base_sha else 'absent'}, "
            f"current={cur_sha[:12] if cur_sha else 'absent'}, "
            f"{incoming_label}={inc_sha[:12] if inc_sha else 'absent'}"
        )
        return ThreeWayConflict(
            rel_path=rel_path,
            reason=reason,
            base_sha256=base_sha,
            current_sha256=cur_sha,
            incoming_sha256=inc_sha,
            is_binary=True,
            three_way_preview=preview,
        )

    base_txt = base_bytes.decode("utf-8") if base_bytes is not None else "<absent>"
    cur_txt = current_bytes.decode("utf-8") if current_bytes is not None else "<absent>"
    inc_txt = incoming_bytes.decode("utf-8") if incoming_bytes is not None else "<absent>"
    preview = (
        f"<<<<<<< CURRENT ({rel_path})\n"
        f"{cur_txt.rstrip(chr(10))}\n"
        f"||||||| BASE\n"
        f"{base_txt.rstrip(chr(10))}\n"
        f"=======\n"
        f"{inc_txt.rstrip(chr(10))}\n"
        f">>>>>>> {incoming_label}\n"
    )
    return ThreeWayConflict(
        rel_path=rel_path,
        reason=reason,
        base_sha256=base_sha,
        current_sha256=cur_sha,
        incoming_sha256=inc_sha,
        is_binary=False,
        base_text=base_txt,
        current_text=cur_txt,
        incoming_text=inc_txt,
        three_way_preview=preview,
    )


def _journal_path(manager: WorkspaceRunManager, batch_id: str) -> Path:
    return manager.journals_dir / f"{batch_id}.json"


def _save_journal(manager: WorkspaceRunManager, journal: ApplyBatchJournal) -> Path:
    path = _journal_path(manager, journal.batch_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(journal.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_apply_journal(
    manager: WorkspaceRunManager,
    batch_id: str,
) -> ApplyBatchJournal | None:
    """加载持久化分批应用事务日志。"""
    p = _journal_path(manager, batch_id)
    if not p.is_file():
        return None
    return ApplyBatchJournal.from_dict(json.loads(p.read_text(encoding="utf-8")))


def _precheck_items(
    items: list[FileDiffItem],
    *,
    source_root: Path,
    baseline_dir: Path,
    work_dir: Path,
    run_id: str,
) -> list[ThreeWayConflict]:
    """
    预检选中文件与主工作区当前摘要是否同基线一致；不匹配则返回三方冲突列表。
    """
    conflicts: list[ThreeWayConflict] = []
    for item in items:
        if item.change_kind == FileChangeKind.ADDED:
            cur_b = _read_optional(source_root / item.rel_path)
            inc_b = _read_optional(work_dir / item.rel_path)
            if cur_b is not None:
                conflicts.append(
                    _build_three_way_conflict(
                        rel_path=item.rel_path,
                        reason="target file already exists in main workspace",
                        base_bytes=None,
                        current_bytes=cur_b,
                        incoming_bytes=inc_b,
                        incoming_label=f"TASK:{run_id}",
                    )
                )
            continue

        if item.change_kind == FileChangeKind.RENAMED and item.old_path:
            base_b = _read_optional(baseline_dir / item.old_path)
            cur_old_b = _read_optional(source_root / item.old_path)
            cur_new_b = _read_optional(source_root / item.rel_path)
            inc_b = _read_optional(work_dir / item.rel_path)
            cur_old_sha = sha256_bytes(cur_old_b) if cur_old_b is not None else None
            if cur_old_sha != item.base_sha256:
                conflicts.append(
                    _build_three_way_conflict(
                        rel_path=item.old_path,
                        reason="rename source modified or deleted in main workspace since baseline",
                        base_bytes=base_b,
                        current_bytes=cur_old_b,
                        incoming_bytes=inc_b,
                        incoming_label=f"TASK:{run_id}",
                    )
                )
            if cur_new_b is not None:
                conflicts.append(
                    _build_three_way_conflict(
                        rel_path=item.rel_path,
                        reason="rename destination already exists in main workspace",
                        base_bytes=None,
                        current_bytes=cur_new_b,
                        incoming_bytes=inc_b,
                        incoming_label=f"TASK:{run_id}",
                    )
                )
            continue

        # MODIFIED 或 DELETED
        base_b = _read_optional(baseline_dir / item.rel_path)
        cur_b = _read_optional(source_root / item.rel_path)
        inc_b = (
            None
            if item.change_kind == FileChangeKind.DELETED
            else _read_optional(work_dir / item.rel_path)
        )
        cur_sha = sha256_bytes(cur_b) if cur_b is not None else None
        if cur_sha != item.base_sha256:
            conflicts.append(
                _build_three_way_conflict(
                    rel_path=item.rel_path,
                    reason="main workspace file diverged from task baseline",
                    base_bytes=base_b,
                    current_bytes=cur_b,
                    incoming_bytes=inc_b,
                    incoming_label=f"TASK:{run_id}",
                )
            )
    return conflicts


def apply_workspace_changes(
    manager: WorkspaceRunManager,
    workspace_id: str,
    *,
    selected_paths: Sequence[str] | None = None,
    settings: Settings | None = None,
    fault_injector: Callable[[int, FileDiffItem], None] | None = None,
) -> ApplyResult:
    """
    将任务隔离工作区中选中的文件安全应用到主工作区。

    流程：
    1. 计算相对不可变基线的差异并按 ``selected_paths`` 筛选；
    2. 全批预检主工作区当前摘要：若存在任意冲突，立即返回三方差异并中止（主工作区零修改）；
    3. 备份全部受影响原始文件、构造逆向补丁并落盘 ``in_progress`` 事务日志；
    4. 加路径写锁逐文件写入主工作区并更新日志进度（可由 ``fault_injector`` 模拟中途异常）；
    5. 部分接受时自动令原验证结论失效（降级为 ``unverified``）；更新任务审查状态。
    """
    rec = manager.get(workspace_id)
    if rec is None:
        raise KeyError(f"unknown workspace_id: {workspace_id}")

    source_root = Path(rec.source_root).resolve()
    baseline_dir = Path(rec.baseline_snapshot_dir).resolve()
    work_dir = Path(rec.isolated_root).resolve()

    report = build_workspace_diff(
        manager,
        workspace_id,
        selected_paths=selected_paths,
        settings=settings,
    )
    all_changed = [f.rel_path for f in report.files]
    chosen = [f for f in report.files if f.selected]
    if not chosen:
        return ApplyResult(
            ok=True,
            status="empty",
            verification_state=rec.verification_state,
            reason="no selected changes to apply",
        )

    conflicts = _precheck_items(
        chosen,
        source_root=source_root,
        baseline_dir=baseline_dir,
        work_dir=work_dir,
        run_id=rec.run_id,
    )
    if conflicts:
        return ApplyResult(
            ok=False,
            status="conflict",
            conflicts=conflicts,
            verification_state=rec.verification_state,
            reason=f"{len(conflicts)} conflict(s) detected; automatic apply stopped",
        )

    batch_id = f"batch_{uuid.uuid4().hex[:12]}"
    backup_dir = (manager.journals_dir / f"{batch_id}_backup").resolve()
    backup_dir.mkdir(parents=True, exist_ok=True)

    partial = len(chosen) < len(report.files)
    ver_before = rec.verification_state
    ver_invalidated = partial and (ver_before == "verified")
    ver_after = "unverified" if partial else ver_before

    # 先为整批所有待改文件写好物理备份与逆向条目
    rev_entries: list[ReversePatchEntry] = []
    lock_paths: list[Path] = []
    for idx, item in enumerate(chosen):
        dest_p = (source_root / item.rel_path).resolve()
        lock_paths.append(dest_p)
        cur_b = _read_optional(dest_p)
        bak_path: str | None = None
        if cur_b is not None:
            bf = backup_dir / f"{idx:04d}_cur.bak"
            bf.write_bytes(cur_b)
            bak_path = str(bf)

        old_bak_path: str | None = None
        old_existed = False
        if item.change_kind == FileChangeKind.RENAMED and item.old_path:
            old_p = (source_root / item.old_path).resolve()
            lock_paths.append(old_p)
            old_b = _read_optional(old_p)
            if old_b is not None:
                old_existed = True
                obf = backup_dir / f"{idx:04d}_old.bak"
                obf.write_bytes(old_b)
                old_bak_path = str(obf)

        rev_entries.append(
            ReversePatchEntry(
                rel_path=item.rel_path,
                change_kind=item.change_kind.value,
                old_path=item.old_path,
                base_sha256=item.base_sha256,
                applied_sha256=item.new_sha256,
                backup_file=bak_path,
                old_backup_file=old_bak_path,
                existed_before=(cur_b is not None),
                old_existed_before=old_existed,
                written=False,
            )
        )

    journal = ApplyBatchJournal(
        batch_id=batch_id,
        workspace_id=rec.workspace_id,
        run_id=rec.run_id,
        source_root=str(source_root),
        status="in_progress",
        created_at=datetime.now(timezone.utc).isoformat(),
        selected_paths=[x.rel_path for x in chosen],
        all_changed_paths=all_changed,
        partial_apply=partial,
        verification_state_before=ver_before,
        verification_state_after=ver_after,
        verification_invalidated=ver_invalidated,
        backup_dir=str(backup_dir),
        entries=rev_entries,
    )
    _save_journal(manager, journal)

    applied_paths: list[str] = []
    try:
        with locked_write(lock_paths, settings=settings):
            for idx, (item, rev) in enumerate(zip(chosen, rev_entries)):
                if fault_injector is not None:
                    fault_injector(idx, item)

                if item.change_kind == FileChangeKind.DELETED:
                    target = (source_root / item.rel_path).resolve()
                    if target.exists():
                        target.unlink()
                    rev.applied_sha256 = None
                else:
                    if item.change_kind == FileChangeKind.RENAMED and item.old_path:
                        old_p = (source_root / item.old_path).resolve()
                        if old_p.exists():
                            old_p.unlink()
                    raw = (work_dir / item.rel_path).read_bytes()
                    dest = (source_root / item.rel_path).resolve()
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(raw)
                    rev.applied_sha256 = sha256_bytes(dest.read_bytes())

                rev.written = True
                applied_paths.append(item.rel_path)
                _save_journal(manager, journal)
    except Exception as exc:
        journal.error = f"interrupted during apply: {exc}"
        _save_journal(manager, journal)
        return ApplyResult(
            ok=False,
            status="interrupted",
            batch_id=batch_id,
            applied_paths=applied_paths,
            partial_apply=partial,
            verification_state="unverified",
            verification_invalidated=True,
            reason=journal.error,
        )

    journal.status = "applied"
    _save_journal(manager, journal)

    new_review = ReviewStatus.PARTIALLY_APPLIED if partial else ReviewStatus.APPLIED
    new_ws_status = WorkspaceStatus.APPLIED if not partial else WorkspaceStatus.COMPLETED
    ver_reason = (
        "partial apply invalidated prior verification; re-run tests on selected files"
        if partial
        else rec.verification_reason
    )
    manager.update_record(
        workspace_id,
        status=new_ws_status,
        review_status=new_review,
        verification_state=ver_after,
        verification_reason=ver_reason,
        add_applied_batch_id=batch_id,
        has_unexported_artifacts=False if not partial else rec.has_unexported_artifacts,
    )

    return ApplyResult(
        ok=True,
        status="applied",
        batch_id=batch_id,
        applied_paths=applied_paths,
        partial_apply=partial,
        verification_state=ver_after,
        verification_invalidated=ver_invalidated,
        reason="applied cleanly" + (" (partial: prior verification invalidated)" if partial else ""),
    )


def reject_workspace_changes(
    manager: WorkspaceRunManager,
    workspace_id: str,
) -> None:
    """明确拒绝某任务的全部变更（主工作区零触碰，仅更新审查状态为 rejected）。"""
    manager.update_record(
        workspace_id,
        status=WorkspaceStatus.COMPLETED,
        review_status=ReviewStatus.REJECTED,
        has_unexported_artifacts=False,
    )


def _restore_entry_from_backup(source_root: Path, rev: ReversePatchEntry) -> None:
    """按逆向条目将主工作区单个文件（及重命名旧路径）从备份无损恢复。"""
    dest = (source_root / rev.rel_path).resolve()
    if rev.existed_before and rev.backup_file:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(Path(rev.backup_file).read_bytes())
    else:
        if dest.exists():
            dest.unlink()

    if rev.change_kind == FileChangeKind.RENAMED.value and rev.old_path:
        old_p = (source_root / rev.old_path).resolve()
        if rev.old_existed_before and rev.old_backup_file:
            old_p.parent.mkdir(parents=True, exist_ok=True)
            old_p.write_bytes(Path(rev.old_backup_file).read_bytes())


def recover_interrupted_apply(
    manager: WorkspaceRunManager,
    batch_id: str,
    *,
    settings: Settings | None = None,
) -> RevertResult:
    """
    恢复中途中断的 ``in_progress`` 分批应用：把已部分写入的文件按备份无损回滚到应用前状态。
    """
    journal = load_apply_journal(manager, batch_id)
    if journal is None:
        return RevertResult(
            ok=False,
            status="not_found",
            batch_id=batch_id,
            reason=f"unknown apply batch: {batch_id}",
        )
    if journal.status != "in_progress":
        return RevertResult(
            ok=True,
            status=journal.status,
            batch_id=batch_id,
            reason=f"batch already in state {journal.status}",
        )

    source_root = Path(journal.source_root).resolve()
    written_entries = [e for e in journal.entries if e.written]
    lock_paths = [(source_root / e.rel_path).resolve() for e in written_entries]
    reverted: list[str] = []
    with locked_write(lock_paths, settings=settings):
        for rev in reversed(written_entries):
            _restore_entry_from_backup(source_root, rev)
            reverted.append(rev.rel_path)

    journal.status = "recovered_rollback"
    _save_journal(manager, journal)
    return RevertResult(
        ok=True,
        status="recovered_rollback",
        batch_id=batch_id,
        reverted_paths=reverted,
        reason=f"rolled back {len(reverted)} partially written file(s) from backup",
    )


def revert_apply_batch(
    manager: WorkspaceRunManager,
    batch_id: str,
    *,
    settings: Settings | None = None,
) -> RevertResult:
    """
    安全撤销一个已应用的批次。

    撤销前逐文件校验主工作区当前摘要是否仍等于应用后写入的 ``applied_sha256``；
    若用户随后手改了任意文件，拒绝覆盖并输出三方冲突，完整保护用户的手工修改。
    """
    journal = load_apply_journal(manager, batch_id)
    if journal is None:
        return RevertResult(
            ok=False,
            status="not_found",
            batch_id=batch_id,
            reason=f"unknown apply batch: {batch_id}",
        )
    if journal.status == "in_progress":
        return recover_interrupted_apply(manager, batch_id, settings=settings)

    source_root = Path(journal.source_root).resolve()
    conflicts: list[ThreeWayConflict] = []

    # 撤销前二次检查用户改动
    for rev in journal.entries:
        cur_p = (source_root / rev.rel_path).resolve()
        cur_b = _read_optional(cur_p)
        cur_sha = sha256_bytes(cur_b) if cur_b is not None else None
        if cur_sha != rev.applied_sha256:
            bak_b = (
                Path(rev.backup_file).read_bytes()
                if (rev.existed_before and rev.backup_file and Path(rev.backup_file).is_file())
                else None
            )
            conflicts.append(
                _build_three_way_conflict(
                    rel_path=rev.rel_path,
                    reason="user modified file after apply; revert stopped to protect manual edits",
                    base_bytes=None,
                    current_bytes=cur_b,
                    incoming_bytes=bak_b,
                    incoming_label=f"REVERT_TO_PRE_{batch_id}",
                )
            )
        if rev.change_kind == FileChangeKind.RENAMED.value and rev.old_path:
            old_p = (source_root / rev.old_path).resolve()
            old_cur = _read_optional(old_p)
            if old_cur is not None:
                old_bak = (
                    Path(rev.old_backup_file).read_bytes()
                    if (rev.old_backup_file and Path(rev.old_backup_file).is_file())
                    else None
                )
                conflicts.append(
                    _build_three_way_conflict(
                        rel_path=rev.old_path,
                        reason="original rename path recreated by user; revert stopped",
                        base_bytes=None,
                        current_bytes=old_cur,
                        incoming_bytes=old_bak,
                        incoming_label=f"REVERT_TO_PRE_{batch_id}",
                    )
                )

    if conflicts:
        return RevertResult(
            ok=False,
            status="conflict",
            batch_id=batch_id,
            conflicts=conflicts,
            reason=f"{len(conflicts)} conflict(s) detected on revert; manual edits preserved",
        )

    lock_paths: list[Path] = []
    for rev in journal.entries:
        lock_paths.append((source_root / rev.rel_path).resolve())
        if rev.old_path:
            lock_paths.append((source_root / rev.old_path).resolve())

    reverted: list[str] = []
    with locked_write(lock_paths, settings=settings):
        for rev in reversed(journal.entries):
            _restore_entry_from_backup(source_root, rev)
            reverted.append(rev.rel_path)

    journal.status = "reverted"
    _save_journal(manager, journal)
    if manager.get(journal.workspace_id) is not None:
        manager.update_record(
            journal.workspace_id,
            status=WorkspaceStatus.REVERTED,
            verification_state="unverified",
            verification_reason=f"batch {batch_id} reverted",
        )
    return RevertResult(
        ok=True,
        status="reverted",
        batch_id=batch_id,
        reverted_paths=reverted,
        reason=f"reverted {len(reverted)} file(s) cleanly",
    )


def reverify_applied_workspace(
    manager: WorkspaceRunManager,
    workspace_id: str,
    test_command: str,
    *,
    timeout_sec: float = 60.0,
    settings: Settings | None = None,
) -> ReverifyResult:
    """
    在最终选中并已应用的主工作区版本上重新运行测试命令，刷新任务验证状态。
    """
    rec = manager.get(workspace_id)
    if rec is None:
        raise KeyError(f"unknown workspace_id: {workspace_id}")
    source_root = Path(rec.source_root).resolve()
    req = ExecutionRequest(
        command=test_command,
        working_directory=".",
        workspace_root=source_root,
        limits=ExecutionLimits(timeout_sec=timeout_sec),
        skip_policy_check=True,
    )
    res = execute_command(req, settings=settings)
    state = "verified" if res.ok and res.exit_code == 0 else "failed"
    reason = (
        f"reverified on applied workspace ({test_command})"
        if state == "verified"
        else f"reverify failed (exit={res.exit_code}): {test_command}"
    )
    manager.update_record(
        workspace_id,
        verification_state=state,
        verification_reason=reason,
    )
    return ReverifyResult(
        ok=(state == "verified"),
        verification_state=state,
        exit_code=res.exit_code,
        command=test_command,
        stdout=res.stdout,
        stderr=res.stderr,
        reason=reason,
    )
