"""
S3-T2（WS-DIFF）：任务级基线差异审查、按文件选择与可无损重放补丁导出。

核心特性：
1. 直接对比不可变基线快照（``baseline_snapshot_dir``）与任务隔离工作区（``isolated_root``），
   因此无论是 Agent 文件工具写入还是 Shell 命令产生的修改、删除、重命名与二进制文件变更都会被完整捕获。
2. 支持精确哈希与高相似度文本重命名识别（``old_path`` -> ``rel_path``）。
3. 支持按文件子集导出 ``WorkspacePatchBundle``（同时包含可读 unified diff 文本与精确字节重放清单），
   并可通过 ``replay_patch_bundle`` 在干净基线上 100% 字节级无损重放与摘要核验。
"""

from __future__ import annotations

import base64
import difflib
import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from app.config import Settings, get_settings
from app.security.privacy_filter import PrivacyChannel, is_path_blocked_for_channel
from app.workspaces.baseline import (
    _SKIP_SCAN_DIRS,
    is_binary_bytes,
    sha256_bytes,
)
from app.workspaces.isolation import WorkspaceRunManager, WorkspaceRunRecord


class FileChangeKind(str, Enum):
    """单文件相对基线的变更类型。"""

    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"


@dataclass
class FileDiffItem:
    """单个变更文件的审查视图。"""

    rel_path: str
    change_kind: FileChangeKind
    is_binary: bool
    old_path: str | None = None
    base_sha256: str | None = None
    new_sha256: str | None = None
    base_size: int = 0
    new_size: int = 0
    additions: int = 0
    deletions: int = 0
    unified_diff: str = ""
    verification_state: str = "unverified"
    selected: bool = True

    @property
    def display_kind(self) -> str:
        """面向审查面板的展示标签：二进制文件标为 ``binary``，其余显示操作类型。"""
        return "binary" if self.is_binary else self.change_kind.value

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 友好字典。"""
        d = asdict(self)
        d["change_kind"] = self.change_kind.value
        d["display_kind"] = self.display_kind
        return d


@dataclass
class WorkspaceDiffReport:
    """一次任务隔离工作区相对其不可变基线的完整差异报告。"""

    workspace_id: str
    run_id: str
    baseline_id: str
    verification_state: str
    verification_reason: str
    files: list[FileDiffItem] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 API 返回字典。"""
        return {
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "baseline_id": self.baseline_id,
            "verification_state": self.verification_state,
            "verification_reason": self.verification_reason,
            "summary": dict(self.summary),
            "files": [f.to_dict() for f in self.files],
        }


@dataclass
class PatchBundleEntry:
    """补丁包内单文件的精确重放描述。"""

    rel_path: str
    change_kind: str
    is_binary: bool
    old_path: str | None = None
    base_sha256: str | None = None
    new_sha256: str | None = None
    content_b64: str | None = None
    unified_diff: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化单条目。"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PatchBundleEntry:
        """从字典恢复单条目。"""
        return cls(
            rel_path=str(data["rel_path"]),
            change_kind=str(data["change_kind"]),
            is_binary=bool(data["is_binary"]),
            old_path=data.get("old_path"),
            base_sha256=data.get("base_sha256"),
            new_sha256=data.get("new_sha256"),
            content_b64=data.get("content_b64"),
            unified_diff=str(data.get("unified_diff", "")),
        )


@dataclass
class WorkspacePatchBundle:
    """可导出、可在相同干净基线上无损重放的补丁包。"""

    bundle_id: str
    workspace_id: str
    run_id: str
    baseline_id: str
    created_at: str
    verification_state: str
    selected_paths: list[str]
    unified_patch_text: str
    entries: list[PatchBundleEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化整个补丁包。"""
        return {
            "bundle_id": self.bundle_id,
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "baseline_id": self.baseline_id,
            "created_at": self.created_at,
            "verification_state": self.verification_state,
            "selected_paths": list(self.selected_paths),
            "unified_patch_text": self.unified_patch_text,
            "entries": [e.to_dict() for e in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkspacePatchBundle:
        """从 JSON 字典恢复补丁包。"""
        return cls(
            bundle_id=str(data["bundle_id"]),
            workspace_id=str(data["workspace_id"]),
            run_id=str(data["run_id"]),
            baseline_id=str(data["baseline_id"]),
            created_at=str(data["created_at"]),
            verification_state=str(data.get("verification_state", "unverified")),
            selected_paths=list(data.get("selected_paths") or []),
            unified_patch_text=str(data.get("unified_patch_text", "")),
            entries=[PatchBundleEntry.from_dict(x) for x in (data.get("entries") or [])],
        )


@dataclass
class ReplayResult:
    """补丁包在目标目录上重放后的校验结果。"""

    ok: bool
    applied_paths: list[str] = field(default_factory=list)
    verified_digests: dict[str, str | None] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _scan_dir_bytes(
    root: Path,
    *,
    settings: Settings | None = None,
) -> dict[str, bytes]:
    """扫描目录中全部普通文件字节（跳过 .git / 缓存目录与 S1-T1 敏感路径）。"""
    s = settings or get_settings()
    base = root.resolve()
    out: dict[str, bytes] = {}
    if not base.is_dir():
        return out
    for cur_dir, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_SCAN_DIRS)
        cur_path = Path(cur_dir)
        for fname in sorted(filenames):
            if cur_path == base and fname == ".git":
                continue
            fpath = cur_path / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            if is_path_blocked_for_channel(fpath, PrivacyChannel.INDEX, settings=s):
                continue
            rel = fpath.relative_to(base).as_posix()
            if any(p in _SKIP_SCAN_DIRS for p in Path(rel).parts):
                continue
            out[rel] = fpath.read_bytes()
    return out


def _make_unified_diff(
    old_label: str,
    new_label: str,
    old_bytes: bytes | None,
    new_bytes: bytes | None,
) -> tuple[str, int, int, bool]:
    """
    为一对字节生成可读 unified diff 及增删行计数。

    若任意一侧为二进制内容，不生成乱码，返回清晰二进制差异说明。
    """
    old_bin = is_binary_bytes(old_bytes) if old_bytes is not None else False
    new_bin = is_binary_bytes(new_bytes) if new_bytes is not None else False
    if old_bin or new_bin:
        old_desc = (
            f"{len(old_bytes)}B sha256={sha256_bytes(old_bytes)[:12]}"
            if old_bytes is not None
            else "absent"
        )
        new_desc = (
            f"{len(new_bytes)}B sha256={sha256_bytes(new_bytes)[:12]}"
            if new_bytes is not None
            else "absent"
        )
        txt = f"Binary files a/{old_label} ({old_desc}) and b/{new_label} ({new_desc}) differ\n"
        return txt, 0, 0, True

    old_lines = (old_bytes.decode("utf-8") if old_bytes is not None else "").splitlines(
        keepends=True
    )
    new_lines = (new_bytes.decode("utf-8") if new_bytes is not None else "").splitlines(
        keepends=True
    )
    from_file = "/dev/null" if old_bytes is None else f"a/{old_label}"
    to_file = "/dev/null" if new_bytes is None else f"b/{new_label}"
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=from_file,
            tofile=to_file,
            lineterm="\n",
        )
    )
    adds = 0
    dels = 0
    for ln in diff_lines:
        if ln.startswith("+++") or ln.startswith("---") or ln.startswith("@@"):
            continue
        if ln.startswith("+"):
            adds += 1
        elif ln.startswith("-"):
            dels += 1
    return "".join(diff_lines), adds, dels, False


def _detect_renames(
    deleted_map: dict[str, bytes],
    added_map: dict[str, bytes],
) -> list[tuple[str, str]]:
    """
    从纯删集合与纯增集合中检测重命名对 ``(old_path, new_path)``。

    步骤 1：按完整 SHA-256 精确匹配（文本/二进制均适用）；
    步骤 2：对剩余文本文件用 ``SequenceMatcher`` 识别相似度 >= 0.75 的最佳配对。
    """
    pairs: list[tuple[str, str]] = []
    used_old: set[str] = set()
    used_new: set[str] = set()

    # 1) 精确内容哈希匹配
    by_hash: dict[str, list[str]] = {}
    for new_p, raw in sorted(added_map.items()):
        by_hash.setdefault(sha256_bytes(raw), []).append(new_p)
    for old_p, raw in sorted(deleted_map.items()):
        h = sha256_bytes(raw)
        cands = [p for p in by_hash.get(h, []) if p not in used_new]
        if cands:
            best_new = cands[0]
            pairs.append((old_p, best_new))
            used_old.add(old_p)
            used_new.add(best_new)

    # 2) 文本高相似度匹配（支持重命名同时小改几行）
    rem_old = [
        p for p in sorted(deleted_map) if p not in used_old and not is_binary_bytes(deleted_map[p])
    ]
    rem_new = [
        p for p in sorted(added_map) if p not in used_new and not is_binary_bytes(added_map[p])
    ]
    scored: list[tuple[float, str, str]] = []
    for old_p in rem_old:
        old_txt = deleted_map[old_p].decode("utf-8", errors="replace")
        for new_p in rem_new:
            new_txt = added_map[new_p].decode("utf-8", errors="replace")
            ratio = difflib.SequenceMatcher(None, old_txt, new_txt).ratio()
            if ratio >= 0.75:
                scored.append((ratio, old_p, new_p))
    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    for _ratio, old_p, new_p in scored:
        if old_p in used_old or new_p in used_new:
            continue
        pairs.append((old_p, new_p))
        used_old.add(old_p)
        used_new.add(new_p)

    return pairs


def build_workspace_diff(
    manager: WorkspaceRunManager,
    workspace_id: str,
    *,
    selected_paths: Sequence[str] | None = None,
    settings: Settings | None = None,
) -> WorkspaceDiffReport:
    """
    从不可变基线快照生成指定任务隔离工作区的完整差异报告。

    同时覆盖文件工具与 Shell 命令产生的全部增、删、改、重命名与二进制变更，
    并在每个文件条目中附带当前任务 ``verification_state``。
    """
    rec = manager.get(workspace_id)
    if rec is None:
        raise KeyError(f"unknown workspace_id: {workspace_id}")
    return build_diff_from_dirs(
        rec,
        Path(rec.baseline_snapshot_dir),
        Path(rec.isolated_root),
        selected_paths=selected_paths,
        settings=settings,
    )


def build_diff_from_dirs(
    record: WorkspaceRunRecord,
    baseline_dir: Path,
    work_dir: Path,
    *,
    selected_paths: Sequence[str] | None = None,
    settings: Settings | None = None,
) -> WorkspaceDiffReport:
    """直接对比给定基线目录与工作目录构造 ``WorkspaceDiffReport``。"""
    base_files = _scan_dir_bytes(baseline_dir, settings=settings)
    work_files = _scan_dir_bytes(work_dir, settings=settings)

    sel_set = set(selected_paths) if selected_paths is not None else None

    deleted_only = {p: base_files[p] for p in base_files if p not in work_files}
    added_only = {p: work_files[p] for p in work_files if p not in base_files}
    rename_pairs = _detect_renames(deleted_only, added_only)
    renamed_old = {o for o, _ in rename_pairs}
    renamed_new = {n for _, n in rename_pairs}

    items: list[FileDiffItem] = []

    # 1) 重命名
    for old_p, new_p in rename_pairs:
        old_b = base_files[old_p]
        new_b = work_files[new_p]
        diff_txt, adds, dels, is_bin = _make_unified_diff(old_p, new_p, old_b, new_b)
        is_sel = True if sel_set is None else (new_p in sel_set or old_p in sel_set)
        items.append(
            FileDiffItem(
                rel_path=new_p,
                old_path=old_p,
                change_kind=FileChangeKind.RENAMED,
                is_binary=is_bin,
                base_sha256=sha256_bytes(old_b),
                new_sha256=sha256_bytes(new_b),
                base_size=len(old_b),
                new_size=len(new_b),
                additions=adds,
                deletions=dels,
                unified_diff=diff_txt,
                verification_state=record.verification_state,
                selected=is_sel,
            )
        )

    # 2) 修改
    for rel in sorted(set(base_files) & set(work_files)):
        old_b = base_files[rel]
        new_b = work_files[rel]
        if old_b == new_b:
            continue
        diff_txt, adds, dels, is_bin = _make_unified_diff(rel, rel, old_b, new_b)
        is_sel = True if sel_set is None else (rel in sel_set)
        items.append(
            FileDiffItem(
                rel_path=rel,
                change_kind=FileChangeKind.MODIFIED,
                is_binary=is_bin,
                base_sha256=sha256_bytes(old_b),
                new_sha256=sha256_bytes(new_b),
                base_size=len(old_b),
                new_size=len(new_b),
                additions=adds,
                deletions=dels,
                unified_diff=diff_txt,
                verification_state=record.verification_state,
                selected=is_sel,
            )
        )

    # 3) 新增
    for rel in sorted(added_only):
        if rel in renamed_new:
            continue
        new_b = work_files[rel]
        diff_txt, adds, dels, is_bin = _make_unified_diff(rel, rel, None, new_b)
        is_sel = True if sel_set is None else (rel in sel_set)
        items.append(
            FileDiffItem(
                rel_path=rel,
                change_kind=FileChangeKind.ADDED,
                is_binary=is_bin,
                base_sha256=None,
                new_sha256=sha256_bytes(new_b),
                base_size=0,
                new_size=len(new_b),
                additions=adds,
                deletions=dels,
                unified_diff=diff_txt,
                verification_state=record.verification_state,
                selected=is_sel,
            )
        )

    # 4) 删除
    for rel in sorted(deleted_only):
        if rel in renamed_old:
            continue
        old_b = base_files[rel]
        diff_txt, adds, dels, is_bin = _make_unified_diff(rel, rel, old_b, None)
        is_sel = True if sel_set is None else (rel in sel_set)
        items.append(
            FileDiffItem(
                rel_path=rel,
                change_kind=FileChangeKind.DELETED,
                is_binary=is_bin,
                base_sha256=sha256_bytes(old_b),
                new_sha256=None,
                base_size=len(old_b),
                new_size=0,
                additions=adds,
                deletions=dels,
                unified_diff=diff_txt,
                verification_state=record.verification_state,
                selected=is_sel,
            )
        )

    items.sort(key=lambda x: (x.rel_path, x.old_path or ""))
    summary = {
        "total": len(items),
        "added": sum(1 for x in items if x.change_kind == FileChangeKind.ADDED),
        "modified": sum(1 for x in items if x.change_kind == FileChangeKind.MODIFIED),
        "deleted": sum(1 for x in items if x.change_kind == FileChangeKind.DELETED),
        "renamed": sum(1 for x in items if x.change_kind == FileChangeKind.RENAMED),
        "binary": sum(1 for x in items if x.is_binary),
        "selected": sum(1 for x in items if x.selected),
    }
    return WorkspaceDiffReport(
        workspace_id=record.workspace_id,
        run_id=record.run_id,
        baseline_id=record.baseline_id,
        verification_state=record.verification_state,
        verification_reason=record.verification_reason,
        files=items,
        summary=summary,
    )


def export_patch_bundle(
    manager: WorkspaceRunManager,
    workspace_id: str,
    *,
    selected_paths: Sequence[str] | None = None,
    output_path: Path | str | None = None,
    settings: Settings | None = None,
) -> WorkspacePatchBundle:
    """
    将任务隔离工作区中选中的文件变更导出为可重放补丁包。

    全量导出并落盘后，会自动登记 ``exported_bundles`` 并标记 ``has_unexported_artifacts=False``。
    """
    rec = manager.get(workspace_id)
    if rec is None:
        raise KeyError(f"unknown workspace_id: {workspace_id}")
    report = build_workspace_diff(
        manager, workspace_id, selected_paths=selected_paths, settings=settings
    )
    work_root = Path(rec.isolated_root).resolve()

    chosen = [f for f in report.files if f.selected]
    entries: list[PatchBundleEntry] = []
    patch_chunks: list[str] = []

    for item in chosen:
        content_b64: str | None = None
        if item.change_kind != FileChangeKind.DELETED:
            raw = (work_root / item.rel_path).read_bytes()
            content_b64 = base64.b64encode(raw).decode("ascii")
        if item.unified_diff:
            patch_chunks.append(item.unified_diff)
        entries.append(
            PatchBundleEntry(
                rel_path=item.rel_path,
                old_path=item.old_path,
                change_kind=item.change_kind.value,
                is_binary=item.is_binary,
                base_sha256=item.base_sha256,
                new_sha256=item.new_sha256,
                content_b64=content_b64,
                unified_diff=item.unified_diff,
            )
        )

    bundle = WorkspacePatchBundle(
        bundle_id=f"patch_{uuid.uuid4().hex[:12]}",
        workspace_id=rec.workspace_id,
        run_id=rec.run_id,
        baseline_id=rec.baseline_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        verification_state=rec.verification_state,
        selected_paths=[e.rel_path for e in entries],
        unified_patch_text="\n".join(patch_chunks),
        entries=entries,
    )

    dest = (
        Path(output_path).resolve()
        if output_path is not None
        else (manager.exports_dir / f"{bundle.bundle_id}.json").resolve()
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        json.dumps(bundle.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    all_exported = len(chosen) == len(report.files)
    manager.update_record(
        workspace_id,
        add_exported_bundle=str(dest),
        has_unexported_artifacts=False if all_exported else rec.has_unexported_artifacts,
    )
    return bundle


def replay_patch_bundle(
    bundle: WorkspacePatchBundle | Path | str,
    target_root: Path | str,
    *,
    verify_baseline: bool = True,
) -> ReplayResult:
    """
    将导出的补丁包在干净基线目录 ``target_root`` 上无损重放并逐文件核验 SHA-256。

    参数：
    - ``bundle``：``WorkspacePatchBundle`` 对象或导出的 JSON 文件路径；
    - ``target_root``：目标干净基线目录；
    - ``verify_baseline``：重放前先检查目标目录内对应文件摘要是否匹配 ``base_sha256``。
    """
    if isinstance(bundle, (str, Path)):
        b = WorkspacePatchBundle.from_dict(
            json.loads(Path(bundle).read_text(encoding="utf-8"))
        )
    else:
        b = bundle

    root = Path(target_root).resolve()
    errors: list[str] = []

    # 预检阶段：校验基线摘要，不通过则零写入
    if verify_baseline:
        for e in b.entries:
            check_rel = e.old_path if e.change_kind == FileChangeKind.RENAMED.value else e.rel_path
            target = (root / (check_rel or e.rel_path)).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                errors.append(f"path escapes target_root: {e.rel_path}")
                continue
            if e.change_kind == FileChangeKind.ADDED.value:
                if target.exists():
                    errors.append(f"expected absent for added file: {e.rel_path}")
            else:
                if not target.is_file():
                    errors.append(f"missing baseline file: {check_rel}")
                elif e.base_sha256 and sha256_bytes(target.read_bytes()) != e.base_sha256:
                    errors.append(f"baseline digest mismatch for {check_rel}")

    if errors:
        return ReplayResult(ok=False, errors=errors)

    applied: list[str] = []
    verified: dict[str, str | None] = {}

    for e in b.entries:
        if e.change_kind == FileChangeKind.DELETED.value:
            p = (root / e.rel_path).resolve()
            if p.exists():
                p.unlink()
            verified[e.rel_path] = None
            applied.append(e.rel_path)
            continue

        if e.change_kind == FileChangeKind.RENAMED.value and e.old_path:
            old_f = (root / e.old_path).resolve()
            if old_f.exists():
                old_f.unlink()
            verified[e.old_path] = None

        raw = base64.b64decode(e.content_b64.encode("ascii")) if e.content_b64 is not None else b""
        dest = (root / e.rel_path).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        actual = sha256_bytes(dest.read_bytes())
        if e.new_sha256 and actual != e.new_sha256:
            errors.append(f"replayed digest mismatch for {e.rel_path}")
        verified[e.rel_path] = actual
        applied.append(e.rel_path)

    return ReplayResult(
        ok=(len(errors) == 0),
        applied_paths=applied,
        verified_digests=verified,
        errors=errors,
    )
