"""
FE-CHAT-B：工作区只读/写入 HTTP（仅 WORKSPACE_ROOT 沙箱）。

供对话壳右栏文件树与编辑器调用；与 Agent fs 工具同一 resolve_safe。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.tools.fs_tools import _SKIP_DIR_NAMES
from app.tools.fs_write import write_text_safe
from app.tools.path_sandbox import PathSandboxError, get_workspace_root, resolve_safe

router = APIRouter(prefix="/workspace", tags=["workspace"])

_MAX_TREE = 500
_MAX_FILE_CHARS = 400_000


class WorkspaceFilePut(BaseModel):
    """保存工作区文本文件。"""

    path: str = Field(..., min_length=1)
    content: str = Field(default="")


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
