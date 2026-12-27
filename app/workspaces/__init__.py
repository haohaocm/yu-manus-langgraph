"""
S3（工作区与变更审查）统一包入口。

涵盖：
- T0 ``WS-BASE``：不可变工作区基线（Git / 非 Git）
- T1 ``WS-RUN``：每任务独立工作树 / 副本与运行时作用域绑定
- T2 ``WS-DIFF``：基线差异审查与可重放补丁导出
- T3 ``WS-APPLY``：三方冲突检测、分批原子应用、中断恢复、部分接受验证失效与安全撤销
- T4 ``WS-GC``：副本生命周期登记、预览与安全清理
"""

from app.workspaces.apply_revert import (
    ApplyBatchJournal,
    ApplyResult,
    ReversePatchEntry,
    ReverifyResult,
    RevertResult,
    ThreeWayConflict,
    apply_workspace_changes,
    load_apply_journal,
    recover_interrupted_apply,
    reject_workspace_changes,
    reverify_applied_workspace,
    revert_apply_batch,
)
from app.workspaces.baseline import (
    BaselineError,
    BaselineFileEntry,
    BaselineMode,
    WorkspaceBaseline,
    capture_workspace_baseline,
    detect_git_repo,
    is_binary_bytes,
    load_baseline_manifest,
    save_baseline_manifest,
    sha256_bytes,
)
from app.workspaces.diff_review import (
    FileChangeKind,
    FileDiffItem,
    PatchBundleEntry,
    ReplayResult,
    WorkspaceDiffReport,
    WorkspacePatchBundle,
    build_diff_from_dirs,
    build_workspace_diff,
    export_patch_bundle,
    replay_patch_bundle,
)
from app.workspaces.isolation import (
    DEFAULT_WORKSPACE_TTL_SEC,
    ReviewStatus,
    WorkspaceIsolationKind,
    WorkspaceRunManager,
    WorkspaceRunRecord,
    WorkspaceStatus,
    get_workspace_manager,
    reset_workspace_manager,
)
from app.workspaces.lifecycle import (
    GcCandidate,
    GcReport,
    execute_workspace_gc,
    preview_workspace_gc,
)

__all__ = [
    "ApplyBatchJournal",
    "ApplyResult",
    "BaselineError",
    "BaselineFileEntry",
    "BaselineMode",
    "DEFAULT_WORKSPACE_TTL_SEC",
    "FileChangeKind",
    "FileDiffItem",
    "GcCandidate",
    "GcReport",
    "PatchBundleEntry",
    "ReplayResult",
    "ReversePatchEntry",
    "ReverifyResult",
    "RevertResult",
    "ReviewStatus",
    "ThreeWayConflict",
    "WorkspaceBaseline",
    "WorkspaceDiffReport",
    "WorkspaceIsolationKind",
    "WorkspacePatchBundle",
    "WorkspaceRunManager",
    "WorkspaceRunRecord",
    "WorkspaceStatus",
    "apply_workspace_changes",
    "build_diff_from_dirs",
    "build_workspace_diff",
    "capture_workspace_baseline",
    "detect_git_repo",
    "execute_workspace_gc",
    "export_patch_bundle",
    "get_workspace_manager",
    "is_binary_bytes",
    "load_apply_journal",
    "load_baseline_manifest",
    "preview_workspace_gc",
    "recover_interrupted_apply",
    "reject_workspace_changes",
    "replay_patch_bundle",
    "reset_workspace_manager",
    "reverify_applied_workspace",
    "revert_apply_batch",
    "save_baseline_manifest",
    "sha256_bytes",
]
