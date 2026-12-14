"""只读加载长期记忆文件（V0 雏形；无进程 cache、不进模、不写盘）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.context.long_mem.layout import AgentMdSections, parse_agent_md_sections
from app.context.long_mem.paths import agent_md_path, preferences_md_path
from app.tools.path_sandbox import get_workspace_root


@dataclass(frozen=True)
class LongMemSnapshot:
    """一次从磁盘读出的长期记忆快照（跨会话真源的内存视图，V0 无共享 cache）。"""

    workspace_root: Path
    agent_md_exists: bool
    preferences_md_exists: bool
    agent_raw: str
    preferences_raw: str
    agent_sections: AgentMdSections

    @property
    def rules_text(self) -> str:
        """合并 Human + Auto 规则正文，供后续进模截断使用。"""
        chunks: list[str] = []
        if self.agent_sections.human.strip():
            chunks.append(self.agent_sections.human.strip())
        if self.agent_sections.auto.strip():
            chunks.append(self.agent_sections.auto.strip())
        return "\n\n".join(chunks)


def load_long_mem(workspace: Path | None = None) -> LongMemSnapshot:
    """
    从工作根只读加载 ``agent.md`` 与 ``preferences.md``。

    文件不存在时对应字段为空字符串、``*_exists=False``，不抛错、不创建文件。
    """
    root = (workspace if workspace is not None else get_workspace_root()).resolve()
    agent_p = agent_md_path(root)
    pref_p = preferences_md_path(root)

    agent_exists = agent_p.is_file()
    pref_exists = pref_p.is_file()
    agent_raw = agent_p.read_text(encoding="utf-8") if agent_exists else ""
    pref_raw = pref_p.read_text(encoding="utf-8") if pref_exists else ""
    sections = parse_agent_md_sections(agent_raw)

    return LongMemSnapshot(
        workspace_root=root,
        agent_md_exists=agent_exists,
        preferences_md_exists=pref_exists,
        agent_raw=agent_raw,
        preferences_raw=pref_raw,
        agent_sections=sections,
    )
