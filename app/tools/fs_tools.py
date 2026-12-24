"""CE-2：本地 list_dir / read_file / grep（经 path_sandbox；纯 Python，不调系统 grep）。

WS-PATH-FIX：另含只读 ``workspace_info``（暴露工作根绝对路径，不扫盘）。
"""

from __future__ import annotations

import re
from pathlib import Path

from langchain_core.tools import tool

from app.config import Settings, get_settings
from app.tools.file_fingerprint import fingerprint_bytes
from app.tools.path_lock import locked_read
from app.tools.path_sandbox import (
    PathSandboxError,
    get_workspace_root,
    project_root,
    read_path_deny_reason,
    resolve_read_safe,
)

# 防止一次列出/读入/命中过多撑爆上下文
_DEFAULT_MAX_ENTRIES = 200
_DEFAULT_MAX_CHARS = 80_000
_DEFAULT_MAX_MATCHES = 50
_SKIP_DIR_NAMES = frozenset(
    {".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache"}
)


def list_dir_entries(
    path: str = ".",
    *,
    root: Path | None = None,
    max_entries: int = _DEFAULT_MAX_ENTRIES,
    settings: Settings | None = None,
) -> str:
    """列出目录项；返回文本。越界/敏感路径/错误以 ``error:`` 前缀说明（便于回喂模型）。"""
    try:
        target = resolve_read_safe(path, root=root, settings=settings)
    except PathSandboxError as exc:
        return f"error: {exc}"

    with locked_read([target]):
        if not target.exists():
            return f"error: path does not exist: {path}"
        if not target.is_dir():
            return f"error: not a directory: {path}"

        items: list[str] = []
        try:
            children = sorted(
                target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
            )
        except OSError as exc:
            return f"error: cannot list {path}: {exc}"

        for child in children:
            if len(items) >= max_entries:
                items.append(f"... truncated, max_entries={max_entries}")
                break
            kind = "dir" if child.is_dir() else "file"
            items.append(f"{kind}\t{child.name}")

        if not items:
            return f"(empty directory) {path}"
        header = f"listing path={path} count={min(len(children), max_entries)}"
        return header + "\n" + "\n".join(items)


def read_file_text(
    path: str,
    *,
    offset: int = 1,
    limit: int = 200,
    root: Path | None = None,
    max_chars: int = _DEFAULT_MAX_CHARS,
    settings: Settings | None = None,
) -> str:
    """
    按行读取文本文件。

    - offset: 起始行号（从 1 开始）
    - limit: 最多返回多少行
    - 头行末尾带 ``sha=``：整文件内容指纹（RBE-STALE 守卫据此判断读后是否被改过）
    """
    try:
        target = resolve_read_safe(path, root=root, settings=settings)
    except PathSandboxError as exc:
        return f"error: {exc}"

    with locked_read([target]):
        if not target.exists():
            return f"error: path does not exist: {path}"
        if not target.is_file():
            return f"error: not a file: {path}"

        if offset < 1:
            return "error: offset must be >= 1"
        if limit < 1:
            return "error: limit must be >= 1"

        try:
            # 粗略拒绝明显二进制
            raw = target.read_bytes()
        except OSError as exc:
            return f"error: cannot read {path}: {exc}"

        if b"\x00" in raw[:8000]:
            return f"error: refuses binary file: {path}"

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")

        lines = text.splitlines()
        start = offset - 1
        chunk = lines[start : start + limit]
        body = "\n".join(chunk)
        if len(body) > max_chars:
            body = body[:max_chars] + f"\n... truncated, max_chars={max_chars}"

        end_line = start + len(chunk)
        meta = f"file={path} lines={offset}-{end_line} of {len(lines)} sha={fingerprint_bytes(raw)}"
        return meta + "\n" + body


def grep_text(
    pattern: str,
    path: str = ".",
    *,
    glob: str = "*",
    root: Path | None = None,
    max_matches: int = _DEFAULT_MAX_MATCHES,
    settings: Settings | None = None,
) -> str:
    """
    在允许的读路径上按正则搜索文本行（跨平台纯 Python，不调用 Linux grep / Windows findstr）。

    - path: 文件或目录（相对工作根，或开关打开时的根外路径）
    - glob: 仅当 path 为目录时，用于匹配文件名（如 ``*.py``）
    """
    if not (pattern or "").strip():
        return "error: pattern is empty"

    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return f"error: invalid regex: {exc}"

    s = settings or get_settings()
    try:
        target = resolve_read_safe(path, root=root, settings=s)
    except PathSandboxError as exc:
        return f"error: {exc}"

    with locked_read([target]):
        if not target.exists():
            return f"error: path does not exist: {path}"

        base = (root if root is not None else get_workspace_root(s)).resolve()
        scope_on = bool(getattr(s, "fs_scope_read_enabled", True))
        files: list[Path] = []
        if target.is_file():
            files = [target]
        elif target.is_dir():
            try:
                for child in target.rglob(glob or "*"):
                    if not child.is_file():
                        continue
                    if any(part in _SKIP_DIR_NAMES for part in child.parts):
                        continue
                    resolved_child = child.resolve()
                    if read_path_deny_reason(resolved_child, settings=s):
                        continue
                    if not scope_on:
                        try:
                            resolved_child.relative_to(base)
                        except ValueError:
                            continue
                    files.append(resolved_child)
            except OSError as exc:
                return f"error: cannot walk {path}: {exc}"
        else:
            return f"error: not a file or directory: {path}"

        hits: list[str] = []
        truncated = False
        for fp in sorted(files):
            try:
                raw = fp.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:8000]:
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", errors="replace")

            try:
                rel = fp.resolve().relative_to(base).as_posix()
            except ValueError:
                rel = fp.resolve().as_posix()

            for i, line in enumerate(text.splitlines(), start=1):
                if rx.search(line):
                    hits.append(f"{rel}:{i}:{line}")
                    if len(hits) >= max_matches:
                        truncated = True
                        break
            if truncated:
                break

        if not hits:
            return (
                f"no matches for pattern={pattern!r} under path={path} glob={glob!r}"
            )

        header = f"matches={len(hits)} pattern={pattern!r} path={path} glob={glob!r}"
        body = "\n".join(hits)
        if truncated:
            body += f"\n... truncated, max_matches={max_matches}"
        return header + "\n" + body


def format_workspace_info(*, settings: Settings | None = None) -> str:
    """组装工作区路径摘要：配置原文、绝对工作根、Agent 仓库根（只读，不列举文件）。"""
    s = settings or get_settings()
    raw = (s.workspace_root or "").strip() or "artifacts/agent_workspace"
    abs_root = get_workspace_root(s)
    return "\n".join(
        [
            f"workspace_root_config={raw}",
            f"workspace_root_abs={abs_root}",
            f"project_root={project_root()}",
            "note: list_dir/read_file/grep may use absolute paths outside workspace_root_abs "
            "except sensitive deny-list paths; write_file/str_replace stay inside the workspace.",
        ]
    )


def format_workspace_fact_line(*, settings: Settings | None = None) -> str:
    """一行工作根绝对路径事实，供 reason 注入（非工具调用）。"""
    return f"[workspace] abs={get_workspace_root(settings)}"


@tool
def workspace_info() -> str:
    """Return the configured workspace root absolute path (and related roots).

    Call when the user asks where the workspace / working directory is, what the
    absolute path is, or what WORKSPACE_ROOT resolves to. Does not list files.
    """
    return format_workspace_info()


@tool
def list_dir(path: str = ".") -> str:
    """List files and subdirectories. Workspace-relative or absolute paths are OK.

    Sensitive deny-list paths (keys, .ssh, .env, Windows system dirs, ...) are rejected.
    Writes still stay inside the workspace root.

    Args:
        path: Relative path from workspace root, or an absolute path (use "." for root).
    """
    return list_dir_entries(path)


@tool
def read_file(path: str, offset: int = 1, limit: int = 200) -> str:
    """Read a text file (line slice). Workspace-relative or absolute paths are OK.

    Sensitive deny-list paths are rejected. Writes still stay inside the workspace root.

    Args:
        path: Relative path from workspace root, or an absolute path.
        offset: 1-based start line (default 1).
        limit: Max number of lines to return (default 200).
    """
    return read_file_text(path, offset=offset, limit=limit)


@tool
def grep(pattern: str, path: str = ".", glob: str = "*") -> str:
    """Search file contents with a regular expression (cross-platform; not the OS grep binary).

    May search outside the workspace except sensitive deny-list paths.

    Args:
        pattern: Regular expression to search for.
        path: File or directory; relative to workspace root or absolute (default ".").
        glob: Filename pattern when searching a directory (e.g. "*.py").
    """
    return grep_text(pattern, path, glob=glob)
