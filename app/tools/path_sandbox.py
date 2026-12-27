"""CE-2.1 / FS-SCOPE：工作根 + 读路径校验（内部库，不是给模型调用的 Agent 工具）。

写路径仍只用 ``resolve_safe``（必须落在工作根内）。
读路径用 ``resolve_read_safe``：开关打开时允许根外，但敏感黑名单硬拒。
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import Settings, get_settings

# S3-T1（WS-RUN）：每任务隔离工作区根作用域（线程/协程安全）
_SCOPED_WORKSPACE_ROOT: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "scoped_workspace_root", default=None
)

# 默认敏感目录名（路径段匹配，大小写不敏感）
_DEFAULT_DENY_DIR_NAMES: frozenset[str] = frozenset(
    {".ssh", ".aws", ".gnupg", ".kube"}
)
# 默认敏感文件名（不含后缀规则）
_DEFAULT_DENY_FILE_NAMES: frozenset[str] = frozenset(
    {"id_rsa", "id_ed25519", ".env"}
)
# 默认敏感后缀
_DEFAULT_DENY_SUFFIXES: tuple[str, ...] = (".pem", ".key")
# Windows 系统目录前缀（resolve 后再比，大小写不敏感）
_DEFAULT_DENY_PREFIXES: tuple[str, ...] = (
    r"c:\windows",
    r"c:\windows\system32",
)


class PathSandboxError(ValueError):
    """路径越界、非法或无法解析时抛出。"""


def project_root() -> Path:
    """本仓库根目录（与 ``app/`` 同级）。"""
    # app/tools/path_sandbox.py → parents[2] = 仓库根
    return Path(__file__).resolve().parents[2]


def get_scoped_workspace_root() -> Path | None:
    """返回当前上下文绑定的任务隔离工作区根；未绑定时返回 None。"""
    return _SCOPED_WORKSPACE_ROOT.get()


@contextmanager
def scoped_workspace_root(root: Path | str) -> Iterator[Path]:
    """
    将当前执行上下文（线程/协程）的工作区根绑定到隔离目录。

    退出上下文时自动还原原值；工具、检索索引、路径锁与执行器均通过
    ``get_workspace_root`` 自动感知该隔离根。
    """
    resolved = Path(root).resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    token = _SCOPED_WORKSPACE_ROOT.set(resolved)
    try:
        yield resolved
    finally:
        _SCOPED_WORKSPACE_ROOT.reset(token)


def get_workspace_root(settings: Settings | None = None) -> Path:
    """
    解析工作区根目录为绝对路径，并确保目录存在。

    优先级：
    1. 若当前上下文通过 ``scoped_workspace_root`` 绑定了任务隔离根，优先返回该隔离根；
    2. 否则按配置 ``workspace_root`` 解析（空→``artifacts/agent_workspace``，``.``→仓库根，
       其他相对路径→相对仓库根拼接，绝对路径→直接使用）。
    """
    scoped = _SCOPED_WORKSPACE_ROOT.get()
    if scoped is not None:
        scoped.mkdir(parents=True, exist_ok=True)
        return scoped
    s = settings or get_settings()
    raw = (s.workspace_root or "").strip() or "artifacts/agent_workspace"
    p = Path(raw)
    if p.is_absolute():
        root = p.resolve()
    elif raw in {".", "./"}:
        root = project_root()
    else:
        root = (project_root() / p).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_safe(
    user_path: str,
    *,
    root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """
    将用户/模型给出的路径解析到工作根内。

    允许：根内相对路径；已位于根下的绝对路径。
    拒绝：逃出根（含 ``..``）、根外绝对路径、空路径、含空字符。
    """
    base = (root if root is not None else get_workspace_root(settings)).resolve()

    text = (user_path or "").strip()
    if not text:
        raise PathSandboxError("path is empty")
    if "\x00" in text:
        raise PathSandboxError("path contains NUL")

    candidate = Path(text)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (base / candidate).resolve()

    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise PathSandboxError(
            f"path escapes workspace root: {text!r} (root={base})"
        ) from exc

    return resolved


def _normalize_user_path(
    user_path: str,
    *,
    root: Path,
) -> Path:
    """
    把用户/模型路径收成绝对路径：空/NUL 拒绝；相对路径相对工作根拼接。

    不做「是否在根内」或黑名单判断。
    """
    text = (user_path or "").strip()
    if not text:
        raise PathSandboxError("path is empty")
    if "\x00" in text:
        raise PathSandboxError("path contains NUL")
    candidate = Path(text)
    if candidate.is_absolute():
        return candidate.resolve()
    return (root / candidate).resolve()


def _split_csv(raw: str) -> list[str]:
    """把逗号分隔配置拆成非空项。"""
    out: list[str] = []
    for part in (raw or "").split(","):
        item = part.strip()
        if item:
            out.append(item)
    return out


def read_path_deny_reason(
    resolved: Path,
    *,
    settings: Settings | None = None,
) -> str | None:
    """
    FS-SCOPE T0：已规范化路径是否命中读黑名单。

    命中则返回短原因；未命中返回 None。不读文件内容。
    """
    s = settings or get_settings()
    extra_dirs = {x.lower() for x in _split_csv(getattr(s, "fs_scope_read_deny_dirs", "") or "")}
    extra_names = {x.lower() for x in _split_csv(getattr(s, "fs_scope_read_deny_names", "") or "")}
    extra_suffixes = tuple(
        x.lower() if x.startswith(".") else f".{x.lower()}"
        for x in _split_csv(getattr(s, "fs_scope_read_deny_suffixes", "") or "")
    )
    extra_prefixes = [
        x.replace("/", "\\").lower().rstrip("\\")
        for x in _split_csv(getattr(s, "fs_scope_read_deny_prefixes", "") or "")
    ]

    deny_dirs = {n.lower() for n in _DEFAULT_DENY_DIR_NAMES} | extra_dirs
    deny_names = {n.lower() for n in _DEFAULT_DENY_FILE_NAMES} | extra_names
    deny_suffixes = tuple(x.lower() for x in _DEFAULT_DENY_SUFFIXES) + extra_suffixes
    deny_prefixes = [
        p.replace("/", "\\").lower().rstrip("\\") for p in _DEFAULT_DENY_PREFIXES
    ] + extra_prefixes

    parts_lower = [p.lower() for p in resolved.parts]
    for part in parts_lower:
        if part in deny_dirs:
            return f"sensitive directory {part!r}"

    name = resolved.name.lower()
    if name in deny_names:
        return f"sensitive file name {resolved.name!r}"
    for suf in deny_suffixes:
        if name.endswith(suf):
            return f"sensitive file suffix {suf!r}"

    as_key = str(resolved).replace("/", "\\").lower().rstrip("\\")
    for prefix in deny_prefixes:
        if as_key == prefix or as_key.startswith(prefix + "\\"):
            return f"sensitive path prefix {prefix!r}"
    return None


def resolve_read_safe(
    user_path: str,
    *,
    root: Path | None = None,
    settings: Settings | None = None,
) -> Path:
    """
    FS-SCOPE T0：解析只读路径。

    - ``FS_SCOPE_READ_ENABLED=false``：行为与 ``resolve_safe`` 相同（仅工作根内）。
    - 开关打开：允许工作根外路径；命中敏感黑名单则 ``PathSandboxError``。
    - 写盘不要调用本函数，继续用 ``resolve_safe``。
    """
    s = settings or get_settings()
    base = (root if root is not None else get_workspace_root(s)).resolve()
    if not bool(getattr(s, "fs_scope_read_enabled", True)):
        return resolve_safe(user_path, root=base, settings=s)

    resolved = _normalize_user_path(user_path, root=base)
    reason = read_path_deny_reason(resolved, settings=s)
    if reason:
        raise PathSandboxError(
            f"read path denied ({reason}): {user_path!r} -> {resolved}"
        )
    return resolved

