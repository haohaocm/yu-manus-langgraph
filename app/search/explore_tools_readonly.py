"""
Explore 只读工具集：按约定仅「读文件」+「读检索索引/向量库」（semantic_search）。

不含 write / shell / MCP 写操作；list_dir、grep 亦不纳入（用户约定收窄）。
"""

from __future__ import annotations

from langchain_core.tools import BaseTool

from app.tools.fs_tools import read_file
from app.tools.search_tools import semantic_search

# 白名单工具名（供测试与校验）
EXPLORE_READONLY_TOOL_NAMES: frozenset[str] = frozenset({"read_file", "semantic_search"})


def load_explore_readonly_tools() -> list[BaseTool]:
    """
    返回 Explore 小 Agent 可用的只读工具列表。

    - read_file：读工作区文件
    - semantic_search：读 hybrid/向量索引（语义检索），视为「读库」而非写库
    """
    return [read_file, semantic_search]


def assert_explore_tools_readonly(tools: list) -> None:
    """校验工具名均在只读白名单内；否则抛 ValueError。"""
    for t in tools:
        name = getattr(t, "name", None) or str(t)
        if name not in EXPLORE_READONLY_TOOL_NAMES:
            raise ValueError(f"explore tool not readonly-allowed: {name}")
