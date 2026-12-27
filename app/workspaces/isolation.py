"""
S3-T1（WS-RUN）：每任务独立工作区（git worktree 或目录副本）与持久化登记管理器。

职责：
1. 为每次运行创建独立的 ``git worktree``（Git 仓库且存在 HEAD 且允许时）或目录副本，
   同时建立并物化不可变基线（S3-T0）。
2. 提供 ``scoped_run_workspace`` 上下文管理器，将 ``get_workspace_root``、文件读写、
   检索索引、路径锁与执行器统一绑定到该隔离根；并发任务彼此不可见，主工作区零修改。
3. 持久化每个受管副本的元数据（``runs/<workspace_id>/meta.json`` 与总表 ``registry.json``），
   进程异常退出后调用 ``recover_workspaces()`` 可完整找回全部受管副本（忽略未知目录）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.tools.path_sandbox import project_root, scoped_workspace_root
from app.workspaces.baseline import (
    BaselineMode,
    WorkspaceBaseline,
    capture_workspace_baseline,
    detect_git_repo,
    load_baseline_manifest,
    save_baseline_manifest,
)

DEFAULT_WORKSPACE_TTL_SEC = 7 * 24 * 3600  # 默认保留 7 天


class WorkspaceIsolationKind(str, Enum):
    """任务工作区的物理隔离形态。"""

    GIT_WORKTREE = "git_worktree"
    DIRECTORY_COPY = "directory_copy"


class WorkspaceStatus(str, Enum):
    """任务隔离工作区运行生命周期状态。"""

    ACTIVE = "active"
    COMPLETED = "completed"
    ABORTED = "aborted"
    APPLIED = "applied"
    REVERTED = "reverted"
    CLEANED = "cleaned"


class ReviewStatus(str, Enum):
    """任务变更审查状态。"""

    UNREVIEWED = "unreviewed"
    PARTIALLY_APPLIED = "partially_applied"
    APPLIED = "applied"
    REJECTED = "rejected"


@dataclass
class WorkspaceRunRecord:
    """单个受管隔离工作区的持久化登记记录。"""

    workspace_id: str
    run_id: str
    owner_id: str
    thread_id: str
    source_root: str
    isolated_root: str
    baseline_id: str
    baseline_mode: str
    baseline_manifest_path: str
    baseline_snapshot_dir: str
    isolation_kind: WorkspaceIsolationKind
    status: WorkspaceStatus = WorkspaceStatus.ACTIVE
    review_status: ReviewStatus = ReviewStatus.UNREVIEWED
    pending_approval: bool = False
    has_unexported_artifacts: bool = True
    verification_state: str = "unverified"
    verification_reason: str = ""
    created_at: float = field(default_factory=time.time)
    last_accessed_at: float = field(default_factory=time.time)
    ttl_sec: float = DEFAULT_WORKSPACE_TTL_SEC
    exported_bundles: list[str] = field(default_factory=list)
    applied_batch_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为可落盘 JSON 字典。"""
        d = asdict(self)
        d["isolation_kind"] = self.isolation_kind.value
        d["status"] = self.status.value
        d["review_status"] = self.review_status.value
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkspaceRunRecord:
        """从 JSON 字典恢复登记记录。"""
        return cls(
            workspace_id=str(data["workspace_id"]),
            run_id=str(data["run_id"]),
            owner_id=str(data.get("owner_id", "default")),
            thread_id=str(data.get("thread_id", "")),
            source_root=str(data["source_root"]),
            isolated_root=str(data["isolated_root"]),
            baseline_id=str(data["baseline_id"]),
            baseline_mode=str(data.get("baseline_mode", BaselineMode.WORKING_SNAPSHOT.value)),
            baseline_manifest_path=str(data["baseline_manifest_path"]),
            baseline_snapshot_dir=str(data["baseline_snapshot_dir"]),
            isolation_kind=WorkspaceIsolationKind(str(data["isolation_kind"])),
            status=WorkspaceStatus(str(data.get("status", WorkspaceStatus.ACTIVE.value))),
            review_status=ReviewStatus(
                str(data.get("review_status", ReviewStatus.UNREVIEWED.value))
            ),
            pending_approval=bool(data.get("pending_approval", False)),
            has_unexported_artifacts=bool(data.get("has_unexported_artifacts", True)),
            verification_state=str(data.get("verification_state", "unverified")),
            verification_reason=str(data.get("verification_reason", "")),
            created_at=float(data.get("created_at", time.time())),
            last_accessed_at=float(data.get("last_accessed_at", time.time())),
            ttl_sec=float(data.get("ttl_sec", DEFAULT_WORKSPACE_TTL_SEC)),
            exported_bundles=list(data.get("exported_bundles") or []),
            applied_batch_ids=list(data.get("applied_batch_ids") or []),
        )


def _atomic_write_json(path: Path, payload: Any) -> None:
    """原子落盘 JSON，避免进程中途崩溃写坏元数据。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _run_git_cmd(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """执行 git worktree 管理子命令。"""
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def _sync_dir_from_snapshot(snapshot_dir: Path, target_dir: Path) -> None:
    """
    将 ``target_dir`` 中的工作文件精确对齐到 ``snapshot_dir``（保留顶层 ``.git`` 指针）。

    用于在 ``git worktree add --detach HEAD`` 之后，将 ``working_snapshot`` 模式中的
    已暂存/未暂存/授权未跟踪文件同步进 worktree，同时移除基线中已删除的 tracked 文件。
    """
    snap = snapshot_dir.resolve()
    dst = target_dir.resolve()
    snap_files: set[str] = set()
    for cur_dir, _dirnames, filenames in os.walk(snap):
        cur_path = Path(cur_dir)
        for fname in filenames:
            src_f = cur_path / fname
            rel = src_f.relative_to(snap).as_posix()
            snap_files.add(rel)
            dest_f = dst / rel
            dest_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dest_f)

    # 移除 worktree 中不在快照里（如工作区已删除或敏感屏蔽）的文件，但绝不碰 .git
    for cur_dir, dirnames, filenames in os.walk(dst, topdown=False):
        cur_path = Path(cur_dir)
        if cur_path == dst:
            dirnames[:] = [d for d in dirnames if d != ".git"]
        for fname in filenames:
            if cur_path == dst and fname == ".git":
                continue
            f = cur_path / fname
            rel = f.relative_to(dst).as_posix()
            if rel not in snap_files:
                try:
                    f.unlink()
                except OSError:
                    pass
        if cur_path != dst:
            try:
                if not any(cur_path.iterdir()):
                    cur_path.rmdir()
            except OSError:
                pass


def _copy_snapshot_to_work(snapshot_dir: Path, work_dir: Path) -> None:
    """将基线快照目录完整复制为独立目录副本（不含任何 .git）。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    snap = snapshot_dir.resolve()
    for cur_dir, _dirnames, filenames in os.walk(snap):
        cur_path = Path(cur_dir)
        rel_dir = cur_path.relative_to(snap)
        out_dir = work_dir / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        for fname in filenames:
            shutil.copy2(cur_path / fname, out_dir / fname)


def _safe_rmtree(path: Path) -> None:
    """兼容 Windows 只读文件属性的目录删除。"""
    if not path.exists():
        return

    def _on_err(func: Any, p: str, _exc: Any) -> None:
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_on_err)


class WorkspaceRunManager:
    """
    受管任务工作区注册与生命周期管理器。

    目录布局（位于 ``storage_root`` 下）：
    - ``registry.json``：全量受管副本索引
    - ``runs/<workspace_id>/meta.json``：单副本持久化元数据（崩溃恢复主依据）
    - ``runs/<workspace_id>/baseline.json``：基线清单
    - ``runs/<workspace_id>/baseline_snapshot/``：不可变基线文件快照
    - ``runs/<workspace_id>/work/``：任务实际隔离工作根（worktree 或目录副本）
    - ``journals/``：S3-T3 应用日志与备份目录
    """

    def __init__(
        self,
        storage_root: Path | str | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings
        if storage_root is not None:
            self.storage_root = Path(storage_root).resolve()
        else:
            s = settings or get_settings()
            raw = str(getattr(s, "workspace_storage_dir", "") or "").strip() or "artifacts/workspaces"
            p = Path(raw)
            self.storage_root = p.resolve() if p.is_absolute() else (project_root() / p).resolve()
        self.runs_dir = self.storage_root / "runs"
        self.journals_dir = self.storage_root / "journals"
        self.exports_dir = self.storage_root / "exports"
        self.registry_path = self.storage_root / "registry.json"
        self._lock = threading.RLock()
        self._records: dict[str, WorkspaceRunRecord] = {}
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.journals_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.recover_workspaces()

    def _persist_locked(self, record: WorkspaceRunRecord | None = None) -> None:
        """在持锁状态下将单个副本元信息与总登记表原子落盘。"""
        if record is not None:
            ws_dir = self.runs_dir / record.workspace_id
            if ws_dir.exists():
                _atomic_write_json(ws_dir / "meta.json", record.to_dict())
        payload = {
            "version": 1,
            "workspaces": {
                wid: rec.to_dict() for wid, rec in sorted(self._records.items())
            },
        }
        _atomic_write_json(self.registry_path, payload)

    def recover_workspaces(self) -> list[WorkspaceRunRecord]:
        """
        从 ``registry.json`` 与 ``runs/*/meta.json`` 恢复所有受管工作区副本。

        即便进程在写 ``registry.json`` 前异常退出，只要单副本 ``meta.json`` 存在，
        依然可完整找回副本；未知目录（无合法 ``meta.json``）绝不纳入登记表。
        """
        with self._lock:
            loaded: dict[str, WorkspaceRunRecord] = {}
            if self.registry_path.is_file():
                try:
                    raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
                    for wid, item in (raw.get("workspaces") or {}).items():
                        rec = WorkspaceRunRecord.from_dict(item)
                        loaded[wid] = rec
                except (OSError, ValueError, KeyError):
                    pass

            if self.runs_dir.is_dir():
                for child in sorted(self.runs_dir.iterdir()):
                    if not child.is_dir():
                        continue
                    meta_file = child / "meta.json"
                    if not meta_file.is_file():
                        continue
                    try:
                        rec = WorkspaceRunRecord.from_dict(
                            json.loads(meta_file.read_text(encoding="utf-8"))
                        )
                    except (OSError, ValueError, KeyError):
                        continue
                    # 仅接收目录名与记录一致的受管目录
                    if rec.workspace_id == child.name:
                        loaded[rec.workspace_id] = rec

            self._records = loaded
            return list(self._records.values())

    def create_run_workspace(
        self,
        source_root: Path | str,
        *,
        run_id: str | None = None,
        owner_id: str = "default",
        thread_id: str = "",
        baseline_mode: BaselineMode | str = BaselineMode.WORKING_SNAPSHOT,
        prefer_worktree: bool | None = None,
        include_untracked: bool = True,
        ttl_sec: float | None = None,
        now: float | None = None,
        settings: Settings | None = None,
    ) -> WorkspaceRunRecord:
        """
        为单次运行创建独立隔离工作区（Git worktree 或目录副本）并持久化登记。

        原工作区任何文件、暂存区与 ``git status`` 均保持不变。
        """
        s = settings or self._settings or get_settings()
        src = Path(source_root).resolve()
        rid = (run_id or f"run_{uuid.uuid4().hex[:10]}").strip()
        wid = f"ws_{uuid.uuid4().hex[:12]}"
        ws_dir = self.runs_dir / wid
        snap_dir = ws_dir / "baseline_snapshot"
        work_dir = ws_dir / "work"
        manifest_path = ws_dir / "baseline.json"
        ws_dir.mkdir(parents=True, exist_ok=True)

        bmode = (
            baseline_mode
            if isinstance(baseline_mode, BaselineMode)
            else BaselineMode(str(baseline_mode))
        )
        baseline = capture_workspace_baseline(
            src,
            mode=bmode,
            snapshot_dir=snap_dir,
            include_untracked=include_untracked,
            settings=s,
        )
        save_baseline_manifest(baseline, manifest_path)

        use_wt = (
            bool(getattr(s, "workspace_prefer_git_worktree", True))
            if prefer_worktree is None
            else bool(prefer_worktree)
        )
        isolation_kind = WorkspaceIsolationKind.DIRECTORY_COPY

        if use_wt and baseline.is_git_repo and baseline.head_commit:
            proc = _run_git_cmd(
                src,
                ["worktree", "add", "--detach", str(work_dir), baseline.head_commit],
            )
            if proc.returncode == 0 and work_dir.is_dir():
                isolation_kind = WorkspaceIsolationKind.GIT_WORKTREE
                if bmode == BaselineMode.WORKING_SNAPSHOT:
                    _sync_dir_from_snapshot(snap_dir, work_dir)
                else:
                    # committed_only 也要移除被 S1-T1 屏蔽的敏感文件（若历史上被提交）
                    _sync_dir_from_snapshot(snap_dir, work_dir)
            else:
                _safe_rmtree(work_dir)
                _copy_snapshot_to_work(snap_dir, work_dir)
        else:
            _copy_snapshot_to_work(snap_dir, work_dir)

        ts = float(now if now is not None else time.time())
        default_ttl = float(
            getattr(s, "workspace_default_ttl_sec", DEFAULT_WORKSPACE_TTL_SEC)
            or DEFAULT_WORKSPACE_TTL_SEC
        )
        record = WorkspaceRunRecord(
            workspace_id=wid,
            run_id=rid,
            owner_id=owner_id or "default",
            thread_id=thread_id or "",
            source_root=str(src),
            isolated_root=str(work_dir.resolve()),
            baseline_id=baseline.baseline_id,
            baseline_mode=bmode.value,
            baseline_manifest_path=str(manifest_path.resolve()),
            baseline_snapshot_dir=str(snap_dir.resolve()),
            isolation_kind=isolation_kind,
            status=WorkspaceStatus.ACTIVE,
            review_status=ReviewStatus.UNREVIEWED,
            pending_approval=False,
            has_unexported_artifacts=True,
            verification_state="unverified",
            created_at=ts,
            last_accessed_at=ts,
            ttl_sec=float(ttl_sec if ttl_sec is not None else default_ttl),
        )
        with self._lock:
            self._records[wid] = record
            self._persist_locked(record)
        return record

    def get(self, workspace_id: str) -> WorkspaceRunRecord | None:
        """按 ``workspace_id`` 获取登记记录。"""
        with self._lock:
            return self._records.get(workspace_id)

    def get_by_run_id(self, run_id: str) -> WorkspaceRunRecord | None:
        """按 ``run_id`` 查找最近创建的受管工作区记录。"""
        with self._lock:
            matches = [r for r in self._records.values() if r.run_id == run_id]
            if not matches:
                return None
            matches.sort(key=lambda x: x.created_at, reverse=True)
            return matches[0]

    def list_records(self, *, include_cleaned: bool = False) -> list[WorkspaceRunRecord]:
        """按创建时间倒序列举受管工作区记录。"""
        with self._lock:
            items = list(self._records.values())
            if not include_cleaned:
                items = [r for r in items if r.status != WorkspaceStatus.CLEANED]
            items.sort(key=lambda x: x.created_at, reverse=True)
            return items

    def load_baseline(self, workspace_id: str) -> WorkspaceBaseline:
        """加载指定隔离工作区对应的不可变基线对象。"""
        rec = self.get(workspace_id)
        if rec is None:
            raise KeyError(f"unknown workspace_id: {workspace_id}")
        return load_baseline_manifest(Path(rec.baseline_manifest_path))

    def update_record(
        self,
        workspace_id: str,
        *,
        status: WorkspaceStatus | None = None,
        review_status: ReviewStatus | None = None,
        pending_approval: bool | None = None,
        has_unexported_artifacts: bool | None = None,
        verification_state: str | None = None,
        verification_reason: str | None = None,
        last_accessed_at: float | None = None,
        ttl_sec: float | None = None,
        add_exported_bundle: str | None = None,
        add_applied_batch_id: str | None = None,
    ) -> WorkspaceRunRecord:
        """线程安全地更新受管工作区状态并原子持久化。"""
        with self._lock:
            rec = self._records.get(workspace_id)
            if rec is None:
                raise KeyError(f"unknown workspace_id: {workspace_id}")
            if status is not None:
                rec.status = status
            if review_status is not None:
                rec.review_status = review_status
            if pending_approval is not None:
                rec.pending_approval = pending_approval
            if has_unexported_artifacts is not None:
                rec.has_unexported_artifacts = has_unexported_artifacts
            if verification_state is not None:
                rec.verification_state = verification_state
            if verification_reason is not None:
                rec.verification_reason = verification_reason
            if ttl_sec is not None:
                rec.ttl_sec = float(ttl_sec)
            if add_exported_bundle:
                rec.exported_bundles.append(add_exported_bundle)
            if add_applied_batch_id and add_applied_batch_id not in rec.applied_batch_ids:
                rec.applied_batch_ids.append(add_applied_batch_id)
            rec.last_accessed_at = float(
                last_accessed_at if last_accessed_at is not None else time.time()
            )
            self._persist_locked(rec)
            return rec

    @contextmanager
    def scoped_run_workspace(
        self,
        workspace_or_id: WorkspaceRunRecord | str,
    ) -> Iterator[WorkspaceRunRecord]:
        """
        将当前执行上下文绑定到该任务的隔离工作区根。

        离开上下文后自动恢复原工作区根，并刷新 ``last_accessed_at``。
        """
        rec = (
            workspace_or_id
            if isinstance(workspace_or_id, WorkspaceRunRecord)
            else self.get(workspace_or_id)
        )
        if rec is None:
            raise KeyError(f"unknown workspace: {workspace_or_id}")
        work_path = Path(rec.isolated_root).resolve()
        if not work_path.is_dir():
            raise FileNotFoundError(f"isolated workspace directory missing: {work_path}")
        self.update_record(rec.workspace_id)
        with scoped_workspace_root(work_path):
            try:
                yield rec
            finally:
                self.update_record(rec.workspace_id)

    def remove_workspace_files(self, workspace_id: str) -> bool:
        """
        物理移除受管副本目录（若是 git worktree 则先执行 ``git worktree remove --force``）。

        只操作登记表中的 ``runs/<workspace_id>``，绝不触碰原仓或未知目录。
        """
        with self._lock:
            rec = self._records.get(workspace_id)
            if rec is None:
                return False
            ws_dir = (self.runs_dir / rec.workspace_id).resolve()
            work_dir = Path(rec.isolated_root).resolve()
            src_root = Path(rec.source_root).resolve()

            if rec.isolation_kind == WorkspaceIsolationKind.GIT_WORKTREE and detect_git_repo(src_root):
                _run_git_cmd(src_root, ["worktree", "remove", "--force", str(work_dir)])
                _run_git_cmd(src_root, ["worktree", "prune"])

            _safe_rmtree(work_dir)
            if ws_dir.exists() and ws_dir.parent == self.runs_dir.resolve():
                _safe_rmtree(ws_dir)

            rec.status = WorkspaceStatus.CLEANED
            self._persist_locked(None)
            return True


_DEFAULT_MANAGER_LOCK = threading.Lock()
_DEFAULT_MANAGER: WorkspaceRunManager | None = None


def get_workspace_manager(settings: Settings | None = None) -> WorkspaceRunManager:
    """获取进程内默认受管工作区管理器单例。"""
    global _DEFAULT_MANAGER
    with _DEFAULT_MANAGER_LOCK:
        if _DEFAULT_MANAGER is None:
            _DEFAULT_MANAGER = WorkspaceRunManager(settings=settings)
        return _DEFAULT_MANAGER


def reset_workspace_manager() -> None:
    """重置默认管理器单例（单测隔离用）。"""
    global _DEFAULT_MANAGER
    with _DEFAULT_MANAGER_LOCK:
        _DEFAULT_MANAGER = None
