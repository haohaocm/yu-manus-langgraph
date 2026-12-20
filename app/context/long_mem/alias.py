"""
LONG-MEM-AGENTS-ALIAS：工作根 AGENTS.md / CLAUDE.md 只读发现与去重。

不写盘、不扫子目录；真源仍是 agent.md。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import Settings, get_settings
from app.context.long_mem.prune import normalize_mem_line_key
from app.tools.path_sandbox import get_workspace_root

# 规范名；磁盘上按大小写不敏感匹配
ALIAS_CANONICAL_NAMES: tuple[str, ...] = ("AGENTS.md", "CLAUDE.md")


@dataclass(frozen=True)
class AliasMemFile:
    """工作根上一份只读别名约定文件。"""

    canonical_name: str
    rel_path: str
    path: Path
    text: str


def resolve_alias_path(root: Path, canonical_name: str) -> Path | None:
    """
    在工作根查找别名文件（大小写不敏感）。

    优先规范名；找不到再扫根目录文件名。逃出沙箱则视为不存在。
    """
    base = root.resolve()
    wanted = (canonical_name or "").strip()
    if not wanted:
        return None

    exact = (base / wanted)
    candidates: list[Path] = []
    if exact.is_file():
        candidates.append(exact)
    else:
        try:
            for child in base.iterdir():
                if child.is_file() and child.name.lower() == wanted.lower():
                    candidates.append(child)
                    break
        except OSError:
            return None

    if not candidates:
        return None
    resolved = candidates[0].resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        return None
    if not resolved.is_file():
        return None
    return resolved


def load_workspace_alias_files(
    workspace: Path | None = None,
    *,
    settings: Settings | None = None,
) -> tuple[AliasMemFile, ...]:
    """
    只读加载工作根别名文件，顺序固定为 AGENTS.md 再 CLAUDE.md。

    缺文件或正文空白则跳过；不创建、不写盘。
    """
    s = settings or get_settings()
    root = (workspace if workspace is not None else get_workspace_root(s)).resolve()
    out: list[AliasMemFile] = []
    for canonical in ALIAS_CANONICAL_NAMES:
        path = resolve_alias_path(root, canonical)
        if path is None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not (text or "").strip():
            continue
        rel = path.name
        out.append(
            AliasMemFile(
                canonical_name=canonical,
                rel_path=rel,
                path=path,
                text=text.strip(),
            )
        )
    return tuple(out)


def _line_keys(text: str) -> set[str]:
    """收集非空行的去重键。"""
    keys: set[str] = set()
    for line in (text or "").splitlines():
        key = normalize_mem_line_key(line)
        if key:
            keys.add(key)
    return keys


def dedupe_alias_text(alias_text: str, occupied_text: str) -> str:
    """丢掉与已占用正文（通常是 agent.md 规则）字面重复的别名行。"""
    occupied = _line_keys(occupied_text)
    kept: list[str] = []
    for line in (alias_text or "").splitlines():
        key = normalize_mem_line_key(line)
        if key and key in occupied:
            continue
        kept.append(line)
        if key:
            occupied.add(key)
    return "\n".join(kept).strip()
