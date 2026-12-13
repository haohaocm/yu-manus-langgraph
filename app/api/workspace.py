"""
FE-CHAT-B：工作区只读/写入/受控 shell HTTP（仅 WORKSPACE_ROOT 沙箱）。

供对话壳右栏文件树、编辑器与一键受控 shell 调用；
与 Agent fs / run_shell 同一 resolve_safe / execute_shell_controlled。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.hitl.policy import match_shell_blacklist
from app.tools.fs_tools import _SKIP_DIR_NAMES
from app.tools.fs_write import write_text_safe
from app.tools.path_sandbox import PathSandboxError, get_workspace_root, resolve_safe
from app.tools.shell_tools import execute_shell_controlled

router = APIRouter(prefix="/workspace", tags=["workspace"])

_MAX_TREE = 500
_MAX_FILE_CHARS = 400_000


class WorkspaceFilePut(BaseModel):
    """保存工作区文本文件。"""

    path: str = Field(..., min_length=1)
    content: str = Field(default="")


class WorkspaceShellPost(BaseModel):
    """人点运行的受控 shell 入参（不经 Agent / LLM）。"""

    command: str = Field(..., min_length=1, description="要执行的命令行")
    working_directory: str = Field(
        default=".",
        description="相对 WORKSPACE_ROOT 的 cwd，默认当前工作根",
    )


def _rel_posix(target: Path, root: Path) -> str:
    """相对工作根的 POSIX 路径；根自身为 ``.``。"""
    try:
        rel = target.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise PathSandboxError("path escapes workspace") from exc
    s = rel.as_posix()
    return s if s not in {".", ""} else "."


@router.get("/tree")
def workspace_tree(path: str = Query(default=".")) -> dict[str, Any]:
    """列出工作区内目录项（JSON）；跳过常见噪音目录。"""
    root = get_workspace_root()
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
def workspace_file_get(path: str = Query(..., min_length=1)) -> dict[str, Any]:
    """读取工作区文本文件全文（有字符上限）。"""
    root = get_workspace_root()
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
def workspace_file_put(body: WorkspaceFilePut) -> dict[str, Any]:
    """覆盖写入工作区文本文件（沙箱内；走 write_text_safe）。"""
    result = write_text_safe(body.path, body.content)
    if result.startswith("error:"):
        low = result.lower()
        if "escape" in low or "sandbox" in low:
            raise HTTPException(status_code=403, detail=result)
        raise HTTPException(status_code=400, detail=result)
    root = get_workspace_root()
    try:
        target = resolve_safe(body.path, root=root)
        rel = _rel_posix(target, root)
    except PathSandboxError:
        rel = body.path
    return {"ok": True, "path": rel, "detail": result}


@router.post("/shell")
def workspace_shell(body: WorkspaceShellPost) -> dict[str, Any]:
    """
    人点一键受控 shell：不经 LLM，复用 execute_shell_controlled + 黑名单。

    入参：command（必填）、working_directory（默认 ``.``）。
    成功出参：ok / exit_code / timed_out / stdout / stderr / cwd / command。
    黑名单或 cwd 出逃 → 403；空命令由模型校验 422；目录不存在等 → 400。
    """
    cmd = (body.command or "").strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="command is empty")

    denied = match_shell_blacklist(cmd)
    if denied:
        raise HTTPException(status_code=403, detail=denied)

    cwd = (body.working_directory or ".").strip() or "."
    # 先显式探路，把出逃统一成 403（与 tree/file 一致）
    try:
        resolve_safe(cwd)
    except PathSandboxError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    report = execute_shell_controlled(cmd, working_directory=cwd)
    if not report.ok:
        err = report.error or "shell failed"
        low = err.lower()
        if "escape" in low or "sandbox" in low:
            raise HTTPException(status_code=403, detail=err)
        raise HTTPException(status_code=400, detail=err)

    return {
        "ok": True,
        "exit_code": report.exit_code,
        "timed_out": report.timed_out,
        "stdout": report.stdout,
        "stderr": report.stderr,
        "cwd": report.cwd,
        "command": report.command,
    }
