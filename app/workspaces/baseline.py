"""
S3-T0（WS-BASE）：工作区不可变基线快照（Git / 非 Git 统一建模）。

设计原则：
1. **只读采集，原仓零污染**：仅调用只读 git 命令与文件读取，不修改 HEAD、暂存区、工作树或未跟踪文件，
   采集前后原仓 ``git status`` 100% 一致。
2. **两种基线模式**：
   - ``committed_only``：仅包含 Git ``HEAD`` 已提交内容（纯提交基线）；
   - ``working_snapshot``：包含当前工作区状态（已暂存 + 未暂存 + 授权未跟踪文件），
     自动跳过 ``.gitignore`` 忽略项、大噪音目录及 S1-T1 敏感路径（``.env`` / ``.ssh`` / ``*.pem`` / ``*.key``）。
3. **非 Git 降级**：非 Git 目录自动走目录文件快照（仅支持 ``working_snapshot``）。
4. **物化只读快照**：可将基线文件物化到独立快照目录，供后续 ``WS-DIFF`` 与 ``WS-APPLY`` 三方对比使用。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.security.privacy_filter import PrivacyChannel, is_path_blocked_for_channel
from app.tools.file_fingerprint import FINGERPRINT_LEN

# 扫描工作区时默认跳过的噪音/管理目录
_SKIP_SCAN_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
    }
)


class BaselineMode(str, Enum):
    """基线模式：仅已提交版本或包含当前工作区修改的快照。"""

    COMMITTED_ONLY = "committed_only"
    WORKING_SNAPSHOT = "working_snapshot"


class BaselineError(ValueError):
    """基线建立失败（如对非 Git 仓库或无提交仓库请求 committed_only）。"""


@dataclass(frozen=True)
class BaselineFileEntry:
    """基线中单个文件的不可变元数据与完整内容摘要。"""

    rel_path: str
    sha256: str
    size: int
    is_binary: bool
    category: str  # committed | staged | unstaged | untracked | workspace_file
    executable: bool = False

    @property
    def fingerprint(self) -> str:
        """兼容 RBE-STALE 的 12 位短指纹。"""
        return self.sha256[:FINGERPRINT_LEN]

    def to_dict(self) -> dict[str, Any]:
        """序列化为可落盘 JSON 字典。"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BaselineFileEntry:
        """从落盘字典反序列化文件条目。"""
        return cls(
            rel_path=str(data["rel_path"]),
            sha256=str(data["sha256"]),
            size=int(data["size"]),
            is_binary=bool(data["is_binary"]),
            category=str(data.get("category", "workspace_file")),
            executable=bool(data.get("executable", False)),
        )


@dataclass
class WorkspaceBaseline:
    """一次工作区基线采集结果（同时记录 Git 元信息与逐文件摘要）。"""

    baseline_id: str
    source_root: str
    is_git_repo: bool
    mode: BaselineMode
    created_at: str
    head_commit: str | None = None
    branch: str | None = None
    staged_files: dict[str, str] = field(default_factory=dict)
    unstaged_files: dict[str, str] = field(default_factory=dict)
    untracked_files: dict[str, str] = field(default_factory=dict)
    ignored_files: list[str] = field(default_factory=list)
    blocked_sensitive_files: list[str] = field(default_factory=list)
    files: dict[str, BaselineFileEntry] = field(default_factory=dict)
    snapshot_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 字典以便持久化与跨进程恢复。"""
        return {
            "baseline_id": self.baseline_id,
            "source_root": self.source_root,
            "is_git_repo": self.is_git_repo,
            "mode": self.mode.value,
            "created_at": self.created_at,
            "head_commit": self.head_commit,
            "branch": self.branch,
            "staged_files": dict(self.staged_files),
            "unstaged_files": dict(self.unstaged_files),
            "untracked_files": dict(self.untracked_files),
            "ignored_files": list(self.ignored_files),
            "blocked_sensitive_files": list(self.blocked_sensitive_files),
            "files": {k: v.to_dict() for k, v in sorted(self.files.items())},
            "snapshot_dir": self.snapshot_dir,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkspaceBaseline:
        """从 JSON 字典恢复 ``WorkspaceBaseline``。"""
        return cls(
            baseline_id=str(data["baseline_id"]),
            source_root=str(data["source_root"]),
            is_git_repo=bool(data["is_git_repo"]),
            mode=BaselineMode(str(data["mode"])),
            created_at=str(data["created_at"]),
            head_commit=data.get("head_commit"),
            branch=data.get("branch"),
            staged_files=dict(data.get("staged_files") or {}),
            unstaged_files=dict(data.get("unstaged_files") or {}),
            untracked_files=dict(data.get("untracked_files") or {}),
            ignored_files=list(data.get("ignored_files") or []),
            blocked_sensitive_files=list(data.get("blocked_sensitive_files") or []),
            files={
                k: BaselineFileEntry.from_dict(v)
                for k, v in (data.get("files") or {}).items()
            },
            snapshot_dir=data.get("snapshot_dir"),
        )


def sha256_bytes(raw: bytes) -> str:
    """计算字节串的完整 64 位 SHA-256 十六进制摘要。"""
    return hashlib.sha256(raw).hexdigest()


def is_binary_bytes(raw: bytes) -> bool:
    """判断内容是否为二进制：含 NUL 字节或无法按 UTF-8 解码则判为二进制。"""
    if b"\x00" in raw:
        return True
    try:
        raw.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def _run_git(
    repo_root: Path,
    args: list[str],
    *,
    binary: bool = False,
) -> subprocess.CompletedProcess[Any]:
    """在只读前提下执行 git 子命令（不修改原仓库状态）。"""
    env = dict(os.environ)
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=not binary,
        encoding=None if binary else "utf-8",
        errors=None if binary else "replace",
        env=env,
        timeout=30,
    )


def detect_git_repo(root: Path) -> bool:
    """
    检测给定目录是否为独立的 Git 仓库根目录。

    必须核验 ``--show-toplevel`` 与 ``root.resolve()`` 一致，避免位于父仓库子目录中的
    非 Git 目录误把父仓库当作当前工作区。
    """
    resolved = root.resolve()
    if not resolved.is_dir() or not (resolved / ".git").exists():
        return False
    try:
        proc = _run_git(resolved, ["rev-parse", "--show-toplevel"])
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    top = str(proc.stdout or "").strip()
    if not top:
        return False
    try:
        return Path(top).resolve() == resolved
    except OSError:
        return False


def _is_sensitive_path(
    abs_path: Path,
    *,
    root: Path,
    settings: Settings | None,
) -> bool:
    """复用 S1-T1 隐私路径过滤规则判断路径是否禁止进入基线/快照。"""
    _ = root
    return bool(
        is_path_blocked_for_channel(
            abs_path,
            PrivacyChannel.INDEX,
            settings=settings,
        )
    )


def _should_skip_rel_path(rel_posix: str) -> bool:
    """判断相对路径是否包含默认跳过的管理/缓存目录段。"""
    parts = Path(rel_posix).parts
    return any(p in _SKIP_SCAN_DIRS for p in parts)


def _read_git_blob(repo_root: Path, rev_spec: str) -> bytes | None:
    """只读提取 Git 对象内容（如 ``HEAD:path`` 或 ``:path``）；不存在返回 None。"""
    proc = _run_git(repo_root, ["show", rev_spec], binary=True)
    if proc.returncode != 0:
        return None
    return bytes(proc.stdout or b"")


def _parse_porcelain_z(raw: bytes) -> list[tuple[str, str, str | None]]:
    """
    解析 ``git status --porcelain=v1 -z --ignored=matching -uall`` 输出。

    返回 ``(xy, path, orig_path)`` 列表；重命名/拷贝条目自带原路径。
    """
    entries: list[tuple[str, str, str | None]] = []
    tokens = raw.split(b"\x00")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        decoded = tok.decode("utf-8", errors="replace")
        if len(decoded) < 4:
            continue
        xy = decoded[:2]
        path = decoded[3:].replace("\\", "/")
        orig: str | None = None
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            if i < len(tokens):
                orig = tokens[i].decode("utf-8", errors="replace").replace("\\", "/")
                i += 1
        entries.append((xy, path, orig))
    return entries


def _git_head_and_branch(repo_root: Path) -> tuple[str | None, str | None]:
    """只读读取 HEAD commit 哈希与当前分支名（无提交时 head 为 None）。"""
    head_proc = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    head = head_proc.stdout.strip() if head_proc.returncode == 0 else None
    branch_proc = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
    return (head or None, branch or None)


def _git_ls_tree_head(repo_root: Path) -> list[tuple[str, str]]:
    """只读枚举 HEAD 下的 ``(mode, rel_posix)`` 文件列表。"""
    proc = _run_git(repo_root, ["ls-tree", "-r", "-z", "HEAD"], binary=True)
    if proc.returncode != 0:
        return []
    out: list[tuple[str, str]] = []
    for rec in (proc.stdout or b"").split(b"\x00"):
        if not rec or b"\t" not in rec:
            continue
        meta_b, path_b = rec.split(b"\t", 1)
        meta_parts = meta_b.decode("utf-8", errors="replace").split()
        if len(meta_parts) < 2 or meta_parts[1] != "blob":
            continue
        mode = meta_parts[0]
        rel = path_b.decode("utf-8", errors="replace").replace("\\", "/")
        out.append((mode, rel))
    return out


def _git_ls_files_tracked(repo_root: Path) -> list[str]:
    """只读枚举当前索引中已跟踪文件的相对 POSIX 路径。"""
    proc = _run_git(repo_root, ["ls-files", "-z"], binary=True)
    if proc.returncode != 0:
        return []
    return [
        p.decode("utf-8", errors="replace").replace("\\", "/")
        for p in (proc.stdout or b"").split(b"\x00")
        if p
    ]


def _write_snapshot_file(snapshot_root: Path, rel_posix: str, raw: bytes) -> None:
    """将单文件字节原子写入基线快照目录。"""
    dest = (snapshot_root / rel_posix).resolve()
    dest.relative_to(snapshot_root.resolve())
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)


def _entry_from_bytes(
    rel_posix: str,
    raw: bytes,
    *,
    category: str,
    executable: bool = False,
) -> BaselineFileEntry:
    """由文件字节构造不可变 ``BaselineFileEntry``。"""
    return BaselineFileEntry(
        rel_path=rel_posix,
        sha256=sha256_bytes(raw),
        size=len(raw),
        is_binary=is_binary_bytes(raw),
        category=category,
        executable=executable,
    )


def _collect_non_git_files(
    root: Path,
    *,
    settings: Settings | None,
    snapshot_root: Path | None,
) -> tuple[dict[str, BaselineFileEntry], list[str]]:
    """扫描非 Git 工作区文件并按需物化到只读快照目录。"""
    files: dict[str, BaselineFileEntry] = {}
    blocked: list[str] = []
    base = root.resolve()
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_SCAN_DIRS)
        cur = Path(dirpath)
        for fname in sorted(filenames):
            fpath = cur / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            rel = fpath.relative_to(base).as_posix()
            if _should_skip_rel_path(rel):
                continue
            if _is_sensitive_path(fpath, root=base, settings=settings):
                blocked.append(rel)
                continue
            raw = fpath.read_bytes()
            files[rel] = _entry_from_bytes(
                rel,
                raw,
                category="workspace_file",
                executable=bool(os.access(fpath, os.X_OK)),
            )
            if snapshot_root is not None:
                _write_snapshot_file(snapshot_root, rel, raw)
    return files, sorted(set(blocked))


def capture_workspace_baseline(
    source_root: Path | str,
    *,
    mode: BaselineMode | str = BaselineMode.WORKING_SNAPSHOT,
    snapshot_dir: Path | str | None = None,
    include_untracked: bool = True,
    settings: Settings | None = None,
) -> WorkspaceBaseline:
    """
    对指定工作区建立不可变基线快照（不修改原工作区或 Git 状态）。

    参数：
    - ``source_root``：主工作区根目录；
    - ``mode``：``committed_only``（仅 HEAD 提交）或 ``working_snapshot``（含暂存/未暂存/授权未跟踪）；
    - ``snapshot_dir``：可选；传入时把基线文件内容物化到该独立目录，供后续差异与三方对比；
    - ``include_untracked``：在 ``working_snapshot`` 模式下是否纳入未跟踪（非忽略且非敏感）文件；
    - ``settings``：用于复用 S1-T1 敏感路径过滤配置。
    """
    s = settings or get_settings()
    root = Path(source_root).resolve()
    if not root.is_dir():
        raise BaselineError(f"workspace root does not exist: {root}")

    bmode = mode if isinstance(mode, BaselineMode) else BaselineMode(str(mode))
    is_git = detect_git_repo(root)
    if bmode == BaselineMode.COMMITTED_ONLY and not is_git:
        raise BaselineError("committed_only baseline requires a Git repository")

    snap_path: Path | None = None
    if snapshot_dir is not None:
        snap_path = Path(snapshot_dir).resolve()
        if snap_path.exists():
            shutil.rmtree(snap_path)
        snap_path.mkdir(parents=True, exist_ok=True)

    baseline_id = f"base_{uuid.uuid4().hex[:12]}"
    now_iso = datetime.now(timezone.utc).isoformat()

    if not is_git:
        files, blocked = _collect_non_git_files(
            root, settings=s, snapshot_root=snap_path
        )
        return WorkspaceBaseline(
            baseline_id=baseline_id,
            source_root=str(root),
            is_git_repo=False,
            mode=bmode,
            created_at=now_iso,
            blocked_sensitive_files=blocked,
            files=files,
            snapshot_dir=str(snap_path) if snap_path is not None else None,
        )

    head_commit, branch = _git_head_and_branch(root)
    if bmode == BaselineMode.COMMITTED_ONLY and not head_commit:
        raise BaselineError("committed_only baseline requires at least one HEAD commit")

    # 只读解析暂存/未暂存/未跟踪/忽略状态
    status_proc = _run_git(
        root,
        ["status", "--porcelain=v1", "-z", "--ignored=matching", "-uall"],
        binary=True,
    )
    porcelain = _parse_porcelain_z(status_proc.stdout or b"")

    staged_files: dict[str, str] = {}
    unstaged_files: dict[str, str] = {}
    untracked_files: dict[str, str] = {}
    ignored_files: list[str] = []
    blocked_sensitive: set[str] = set()

    for xy, rel, _orig in porcelain:
        if _should_skip_rel_path(rel):
            continue
        abs_p = (root / rel).resolve()
        if xy == "!!":
            ignored_files.append(rel.rstrip("/"))
            continue
        if _is_sensitive_path(abs_p, root=root, settings=s):
            blocked_sensitive.add(rel)
            continue
        if xy == "??":
            if include_untracked and abs_p.is_file() and not abs_p.is_symlink():
                untracked_files[rel] = sha256_bytes(abs_p.read_bytes())
            continue
        x_code, y_code = xy[0], xy[1]
        if x_code not in (" ", "?"):
            if x_code == "D":
                staged_files[rel] = "DELETED"
            else:
                blob = _read_git_blob(root, f":{rel}")
                if blob is not None:
                    staged_files[rel] = sha256_bytes(blob)
                elif abs_p.is_file():
                    staged_files[rel] = sha256_bytes(abs_p.read_bytes())
        if y_code not in (" ", "?"):
            if y_code == "D" or not abs_p.is_file():
                unstaged_files[rel] = "DELETED"
            else:
                unstaged_files[rel] = sha256_bytes(abs_p.read_bytes())

    files: dict[str, BaselineFileEntry] = {}

    if bmode == BaselineMode.COMMITTED_ONLY:
        for mode_str, rel in _git_ls_tree_head(root):
            if _should_skip_rel_path(rel):
                continue
            abs_p = (root / rel).resolve()
            if _is_sensitive_path(abs_p, root=root, settings=s):
                blocked_sensitive.add(rel)
                continue
            raw = _read_git_blob(root, f"HEAD:{rel}")
            if raw is None:
                continue
            files[rel] = _entry_from_bytes(
                rel,
                raw,
                category="committed",
                executable=(mode_str == "100755"),
            )
            if snap_path is not None:
                _write_snapshot_file(snap_path, rel, raw)
    else:
        # working_snapshot：所有当前存在的已跟踪文件 + 授权未跟踪文件（不含忽略项与敏感路径）
        tracked = set(_git_ls_files_tracked(root))
        candidate_paths = sorted(tracked | set(untracked_files.keys()))
        for rel in candidate_paths:
            if _should_skip_rel_path(rel):
                continue
            abs_p = (root / rel).resolve()
            if _is_sensitive_path(abs_p, root=root, settings=s):
                blocked_sensitive.add(rel)
                continue
            if not abs_p.is_file() or abs_p.is_symlink():
                # 工作区已删除（暂存删除或未暂存删除）则不包含在当前快照中
                continue
            raw = abs_p.read_bytes()
            if rel in untracked_files:
                cat = "untracked"
            elif rel in unstaged_files:
                cat = "unstaged"
            elif rel in staged_files:
                cat = "staged"
            else:
                cat = "committed"
            files[rel] = _entry_from_bytes(
                rel,
                raw,
                category=cat,
                executable=bool(os.access(abs_p, os.X_OK)),
            )
            if snap_path is not None:
                _write_snapshot_file(snap_path, rel, raw)

    return WorkspaceBaseline(
        baseline_id=baseline_id,
        source_root=str(root),
        is_git_repo=True,
        mode=bmode,
        created_at=now_iso,
        head_commit=head_commit,
        branch=branch,
        staged_files=staged_files,
        unstaged_files=unstaged_files,
        untracked_files=untracked_files,
        ignored_files=sorted(set(ignored_files)),
        blocked_sensitive_files=sorted(blocked_sensitive),
        files=files,
        snapshot_dir=str(snap_path) if snap_path is not None else None,
    )


def save_baseline_manifest(baseline: WorkspaceBaseline, path: Path) -> Path:
    """将基线元数据以原子方式落盘为 JSON 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(baseline.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)
    return path


def load_baseline_manifest(path: Path) -> WorkspaceBaseline:
    """从 JSON 文件加载持久化基线元数据。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    return WorkspaceBaseline.from_dict(data)
