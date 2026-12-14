"""``agent.md`` Human / Auto 分区约定与解析（V0；不调用 LLM）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

SECTION_HUMAN = "Human"
SECTION_AUTO = "Auto"

_HEADING_RE = re.compile(r"^##\s+(\S+)\s*$", re.MULTILINE)

_SKELETON = """# Agent rules

项目级长期规则（跨 thread）。Human 区手写；Auto 区由 Agent 在「记住规则」快路径追加。

## Human

## Auto

"""


@dataclass(frozen=True)
class AgentMdSections:
    """解析后的 ``agent.md`` 分区正文（不含二级标题行本身）。"""

    preamble: str
    human: str
    auto: str
    other: dict[str, str]


def ensure_agent_md_skeleton() -> str:
    """返回标准空骨架全文（含 Human / Auto 空节）。"""
    return _SKELETON


def parse_agent_md_sections(text: str) -> AgentMdSections:
    """
    按 ``##`` 二级标题切分 ``agent.md``。

    识别 ``## Human`` / ``## Auto``（大小写敏感约定用这两个名字）；
    其余二级标题进入 ``other``。标题前的内容进 ``preamble``。
    """
    raw = text or ""
    matches = list(_HEADING_RE.finditer(raw))
    if not matches:
        return AgentMdSections(preamble=raw.strip(), human="", auto="", other={})

    preamble = raw[: matches[0].start()].strip()
    human = ""
    auto = ""
    other: dict[str, str] = {}

    for i, m in enumerate(matches):
        name = m.group(1)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        body = raw[start:end].strip()
        if name == SECTION_HUMAN:
            human = body
        elif name == SECTION_AUTO:
            auto = body
        else:
            other[name] = body

    return AgentMdSections(preamble=preamble, human=human, auto=auto, other=other)


def render_agent_md(
    *,
    preamble: str | None = None,
    human: str = "",
    auto: str = "",
    other: dict[str, str] | None = None,
) -> str:
    """把分区渲染回完整 Markdown（保证含 Human / Auto 节）。"""
    head = (preamble if preamble is not None else "# Agent rules").rstrip()
    parts = [head, "", f"## {SECTION_HUMAN}", "", (human or "").rstrip(), ""]
    parts.extend([f"## {SECTION_AUTO}", "", (auto or "").rstrip(), ""])
    for name, body in (other or {}).items():
        if name in {SECTION_HUMAN, SECTION_AUTO}:
            continue
        parts.extend([f"## {name}", "", (body or "").rstrip(), ""])
    return "\n".join(parts).rstrip() + "\n"
