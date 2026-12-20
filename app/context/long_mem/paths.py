"""LONG-MEM 文件路径常量：相对工作根，不越沙箱。"""

from __future__ import annotations

from pathlib import Path

from app.tools.path_sandbox import get_workspace_root

# 工作根下的规则真源（用户指定名；AGENTS.md / CLAUDE.md 见 alias.py 只读合并）
AGENT_MD_FILENAME = "agent.md"

# 与 agent.md 分离的偏好真源（同工作根，避免占用 README）
PREFERENCES_MD_FILENAME = "preferences.md"


def agent_md_path(workspace: Path | None = None) -> Path:
    """返回工作根下 ``agent.md`` 的绝对路径（不要求文件已存在）。"""
    root = (workspace if workspace is not None else get_workspace_root()).resolve()
    return root / AGENT_MD_FILENAME


def preferences_md_path(workspace: Path | None = None) -> Path:
    """返回工作根下 ``preferences.md`` 的绝对路径（不要求文件已存在）。"""
    root = (workspace if workspace is not None else get_workspace_root()).resolve()
    return root / PREFERENCES_MD_FILENAME
