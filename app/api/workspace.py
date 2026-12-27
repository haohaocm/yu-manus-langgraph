"""
FE-CHAT-B / S1-T0：工作区只读/写入/受控 shell HTTP（全端点经统一授权引擎校验）。

供对话壳右栏文件树、编辑器与一键受控 shell 调用；
所有读写与 Shell 端点均先通过 ``describe_workspace_api_action`` + ``evaluate_action``
与 Agent 工具执行完全一致的授权裁决；未获放行时直接返回 403 且零副作用。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app.config import get_settings
from app.execution import ExecutionRequest, ExitReason, execute_command
from app.hitl.unified_policy import (
    ActionSource,
    PolicyDecision,
    PolicyResult,
    describe_workspace_api_action,
    evaluate_action,
    get_approval_store,
)
from app.tools.fs_tools import _SKIP_DIR_NAMES
from app.tools.fs_write import write_text_safe
from app.tools.path_sandbox import PathSandboxError, get_workspace_root, resolve_safe

router = APIRouter(prefix="/workspace", tags=["workspace"])

_MAX_TREE = 500
_MAX_FILE_CHARS = 400_000


class WorkspaceFilePut(BaseModel):
    """保存工作区文本文件（可选附带绑定式审批凭证 grant_id 与任务归属 task_id）。"""

    path: str = Field(..., min_length=1)
    content: str = Field(default="")
    grant_id: str | None = Field(default=None, description="可选：绑定审批凭证 ID")
    task_id: str | None = Field(default=None, description="可选：任务/会话标识")


class WorkspaceShellPost(BaseModel):
    """人点运行的受控 shell 入参（不经 Agent / LLM；支持可选绑定审批凭证）。"""

    command: str = Field(..., min_length=1, description="要执行的命令行")
    working_directory: str = Field(
        default=".",
        description="相对 WORKSPACE_ROOT 的 cwd，默认当前工作根",
    )
    grant_id: str | None = Field(default=None, description="可选：绑定审批凭证 ID")
    task_id: str | None = Field(default=None, description="可选：任务/会话标识")


def _rel_posix(target: Path, root: Path) -> str:
    """相对工作根的 POSIX 路径；根自身为 ``.``。"""
    try:
        rel = target.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise PathSandboxError("path escapes workspace") from exc
    s = rel.as_posix()
    return s if s not in {".", ""} else "."


def _enforce_workspace_policy(
    operation: str,
    *,
    path: str = "",
    content: str = "",
    command: str = "",
    working_directory: str = ".",
    grant_id: str | None = None,
    task_id: str | None = None,
    root: Path | None = None,
) -> PolicyResult:
    """
    通过统一授权引擎评估工作区 API 动作；非 ALLOW 时抛出 403 且阻止任何副作用。

    同时支持显式传入 ``grant_id``（或 Header ``X-Policy-Grant-Id``）进行绑定式审批核验。
    """
    settings = get_settings()
    ws_root = root if root is not None else get_workspace_root(settings)
    descriptor = describe_workspace_api_action(
        operation,
        path=path,
        content=content,
        command=command,
        working_directory=working_directory,
        workspace_root=ws_root,
        task_id=(task_id or "").strip(),
        settings=settings,
    )
    gid = (grant_id or "").strip() or None
    result = evaluate_action(
        descriptor,
        settings=settings,
        approval_store=get_approval_store() if gid else None,
        grant_id=gid,
        consume_grant=True,
    )
    if result.decision == PolicyDecision.DENY:
        raise HTTPException(
            status_code=403,
            detail=f"policy denied ({result.policy_source}): {result.reason}",
        )
    if result.decision == PolicyDecision.ASK:
        raise HTTPException(
            status_code=403,
            detail=(
                f"approval required ({result.policy_source}; "
                f"digest={result.action_digest[:12]}): {result.reason}"
            ),
        )
    return result


@router.get("/tree")
def workspace_tree(
    path: str = Query(default="."),
    x_policy_task_id: str | None = Header(default=None),
) -> dict[str, Any]:
    """列出工作区内目录项（JSON）；经统一策略校验，跳过常见噪音目录。"""
    root = get_workspace_root()
    _enforce_workspace_policy(
        "tree",
        path=path,
        task_id=x_policy_task_id,
        root=root,
    )
    try:
        target = resolve_safe(path, root=root)
    except PathSandboxError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"not found: {path}")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail=f"not a directory: {path}")

    entries: list[dict[str, Any]] = []
    try:
        children = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    for child in children:
        if len(entries) >= _MAX_TREE:
            break
        if child.is_dir() and child.name in _SKIP_DIR_NAMES:
            continue
        kind = "dir" if child.is_dir() else "file"
        entries.append(
            {
                "name": child.name,
                "kind": kind,
                "path": _rel_posix(child, root),
            }
        )
    return {
        "root": str(root),
        "path": _rel_posix(target, root),
        "entries": entries,
        "truncated": len(children) > len(entries),
    }


@router.get("/file")
def workspace_file_get(
    path: str = Query(..., min_length=1),
    x_policy_task_id: str | None = Header(default=None),
) -> dict[str, Any]:
    """读取工作区文本文件全文（经统一策略校验，有字符上限）。"""
    root = get_workspace_root()
    _enforce_workspace_policy(
        "file_get",
        path=path,
        task_id=x_policy_task_id,
        root=root,
    )
    try:
        target = resolve_safe(path, root=root)
    except PathSandboxError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"not found: {path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"not a file: {path}")
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if b"\x00" in raw[:8000]:
        raise HTTPException(status_code=415, detail="binary file refused")
    text = raw.decode("utf-8", errors="replace")
    truncated = False
    if len(text) > _MAX_FILE_CHARS:
        text = text[:_MAX_FILE_CHARS]
        truncated = True
    return {
        "path": _rel_posix(target, root),
        "content": text,
        "truncated": truncated,
        "size": len(raw),
    }


@router.put("/file")
def workspace_file_put(
    body: WorkspaceFilePut,
    x_policy_grant_id: str | None = Header(default=None),
    x_policy_task_id: str | None = Header(default=None),
) -> dict[str, Any]:
    """覆盖写入工作区文本文件（经统一策略校验后再走 write_text_safe）。"""
    root = get_workspace_root()
    policy = _enforce_workspace_policy(
        "file_put",
        path=body.path,
        content=body.content,
        grant_id=body.grant_id or x_policy_grant_id,
        task_id=body.task_id or x_policy_task_id,
        root=root,
    )
    result = write_text_safe(body.path, body.content, root=root)
    if result.startswith("error:"):
        low = result.lower()
        if "escape" in low or "sandbox" in low:
            raise HTTPException(status_code=403, detail=result)
        raise HTTPException(status_code=400, detail=result)
    try:
        target = resolve_safe(body.path, root=root)
        rel = _rel_posix(target, root)
    except PathSandboxError:
        rel = body.path
    return {
        "ok": True,
        "path": rel,
        "detail": result,
        "policy_source": policy.policy_source,
    }


@router.post("/shell")
def workspace_shell(
    body: WorkspaceShellPost,
    x_policy_grant_id: str | None = Header(default=None),
    x_policy_task_id: str | None = Header(default=None),
) -> dict[str, Any]:
    """
    人点一键受控 shell：与 Agent run_shell 共用同一 ``execute_command`` 执行入口。

    统一完成 S1-T0 授权门禁、目录沙箱、环境变量白名单与受影响文件统计；
    未授权、黑名单或 cwd 出逃均返回 403 且不启动进程；隔离运行时不可用返回 503。
    """
    cmd = (body.command or "").strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="command is empty")

    cwd = (body.working_directory or ".").strip() or "."
    settings = get_settings()
    root = get_workspace_root(settings)
    gid = (body.grant_id or x_policy_grant_id or "").strip() or None
    tid = (body.task_id or x_policy_task_id or "").strip()

    req = ExecutionRequest(
        command=cmd,
        working_directory=cwd,
        workspace_root=root,
        source=ActionSource.WORKSPACE_API,
        task_id=tid,
        grant_id=gid,
    )
    result = execute_command(req, settings=settings)

    if not result.ok:
        err = result.error or "shell failed"
        if result.exit_reason == ExitReason.UNAUTHORIZED:
            raise HTTPException(status_code=403, detail=err)
        if result.exit_reason == ExitReason.RUNTIME_UNAVAILABLE:
            raise HTTPException(status_code=503, detail=err)
        if result.exit_reason == ExitReason.INVALID_CWD:
            low = err.lower()
            if "escape" in low or "sandbox" in low:
                raise HTTPException(status_code=403, detail=err)
            raise HTTPException(status_code=400, detail=err)
        raise HTTPException(status_code=400, detail=err)

    return {
        "ok": True,
        "backend": result.backend,
        "exit_code": result.exit_code,
        "exit_reason": result.exit_reason.value,
        "timed_out": result.timed_out,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "cwd": result.cwd,
        "command": result.command,
        "affected_files": list(result.affected_files),
        "events": [e.to_dict() for e in result.events],
        "policy_source": result.policy_source,
    }
