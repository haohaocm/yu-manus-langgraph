"""
LONG-MEM-NEST：子目录 agent.md 祖先链解析与按需加载。

N0：只算路径链。N1：按链读盘得到分层规则正文（不全树扫描）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import Settings
from app.context.long_mem.layout import AgentMdSections, parse_agent_md_sections
from app.context.long_mem.paths import AGENT_MD_FILENAME
from app.tools.path_sandbox import PathSandboxError, get_workspace_root, resolve_safe


@dataclass(frozen=True)
class AgentMdLayer:
    """祖先链上某一层已存在的 ``agent.md``（相对路径 + 规则正文）。"""

    rel_path: str
    rules_text: str
    sections: AgentMdSections


def _looks_like_file_name(name: str) -> bool:
    """最后一段像文件名（含后缀）时，焦点取其所在目录。"""
    n = (name or "").strip()
    if not n or n in {".", ".."}:
        return False
    if n == AGENT_MD_FILENAME:
        return False
    return "." in n


def normalize_focus_rel(focus: str | None) -> str:
    """
    把用户/工具给出的焦点规范成相对工作根的目录串（posix）。

    空 / ``.`` / ``./`` → ``.``。
    """
    raw = (focus or "").strip().replace("\\", "/")
    if not raw or raw in {".", "./"}:
        return "."
    return raw.rstrip("/") or "."


def resolve_agent_md_chain(
    workspace: Path | None = None,
    focus: str = ".",
    *,
    settings: Settings | None = None,
) -> tuple[str, ...]:
    """
    计算从工作根到焦点目录的 ``agent.md`` 相对路径链（由浅到深）。

    - 焦点可为目录（``pkg/auth``）或文件（``pkg/auth/a.py`` → 目录 ``pkg/auth``）。
    - **不**检查文件是否存在；**不** glob 全树。
    - 焦点逃出沙箱或非法 → 仅返回根 ``agent.md``。

    返回示例::

        (\"agent.md\",)
        (\"agent.md\", \"pkg/agent.md\", \"pkg/auth/agent.md\")
    """
    root = (workspace if workspace is not None else get_workspace_root(settings)).resolve()
    focus_norm = normalize_focus_rel(focus)
    if focus_norm == ".":
        return (AGENT_MD_FILENAME,)

    try:
        resolved = resolve_safe(focus_norm, root=root, settings=settings)
    except PathSandboxError:
        return (AGENT_MD_FILENAME,)

    try:
        rel = resolved.relative_to(root)
    except ValueError:
        return (AGENT_MD_FILENAME,)

    parts = list(rel.parts)
    if parts and _looks_like_file_name(parts[-1]):
        parts = parts[:-1]

    chain: list[str] = [AGENT_MD_FILENAME]
    acc: list[str] = []
    for part in parts:
        if part in {".", ""}:
            continue
        if part == "..":
            # resolve_safe 已拒绝逃逸；防御性回退
            return (AGENT_MD_FILENAME,)
        acc.append(part)
        chain.append("/".join(acc) + "/" + AGENT_MD_FILENAME)
    return tuple(chain)


def resolve_agent_md_abs_paths(
    workspace: Path | None = None,
    focus: str = ".",
    *,
    settings: Settings | None = None,
    only_existing: bool = False,
) -> tuple[Path, ...]:
    """
    将祖先链转为绝对 Path；``only_existing=True`` 时跳过磁盘上不存在的文件。

    N0 单测以相对链为主；读盘过滤给 N1 复用，此处可选。
    """
    root = (workspace if workspace is not None else get_workspace_root(settings)).resolve()
    rels = resolve_agent_md_chain(root, focus, settings=settings)
    out: list[Path] = []
    for rel in rels:
        path = (root / rel).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if only_existing and not path.is_file():
            continue
        out.append(path)
    return tuple(out)


def _layer_rules_text(sections: AgentMdSections) -> str:
    """合并一层 Human + Auto 正文。"""
    chunks: list[str] = []
    if sections.human.strip():
        chunks.append(sections.human.strip())
    if sections.auto.strip():
        chunks.append(sections.auto.strip())
    return "\n\n".join(chunks)


def load_agent_md_layers(
    workspace: Path | None = None,
    focus: str = ".",
    *,
    settings: Settings | None = None,
) -> tuple[AgentMdLayer, ...]:
    """
    N1：按祖先链**只读已存在**的 ``agent.md``，由浅到深返回分层规则。

    缺文件跳过；不创建、不写盘、不扫描链外目录。
    """
    root = (workspace if workspace is not None else get_workspace_root(settings)).resolve()
    layers: list[AgentMdLayer] = []
    for rel in resolve_agent_md_chain(root, focus, settings=settings):
        path = (root / rel).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8")
        sections = parse_agent_md_sections(raw)
        text = _layer_rules_text(sections)
        if not text.strip():
            # 空骨架也记一层？跳过无规则层，避免占预算
            continue
        layers.append(
            AgentMdLayer(rel_path=rel, rules_text=text, sections=sections)
        )
    return tuple(layers)


# N2：哪些工具成功后可更新长期记忆焦点
_FOCUS_TOOL_NAMES = frozenset(
    {
        "read_file",
        "write_file",
        "str_replace",
        "list_dir",
        "grep",
        "run_shell",
    }
)


def tool_result_looks_successful(content: str) -> bool:
    """粗判工具返回是否成功（失败串不更新焦点）。"""
    text = (content or "").strip()
    if not text:
        return False
    lower = text.lower()
    for prefix in (
        "error",
        "failed",
        "exception",
        "path escapes",
        "permission",
        "traceback",
    ):
        if lower.startswith(prefix):
            return False
    return True


def focus_rel_from_tool_args(
    tool_name: str,
    args: dict | None,
    *,
    workspace: Path | None = None,
    settings: Settings | None = None,
) -> str | None:
    """
    从单次工具参数推导焦点目录（相对工作根，posix）。

    ``run_shell`` 用 cwd；文件类工具用 ``path`` 所在目录。出逃或无关工具 → None。
    """
    name = (tool_name or "").strip()
    if name not in _FOCUS_TOOL_NAMES:
        return None
    root = (workspace if workspace is not None else get_workspace_root(settings)).resolve()
    args = args or {}

    if name == "run_shell":
        target = str(args.get("working_directory") or args.get("cwd") or ".").strip() or "."
    else:
        path_val = args.get("path")
        if not isinstance(path_val, str) or not path_val.strip():
            return None
        target = path_val.strip()

    try:
        resolved = resolve_safe(target, root=root, settings=settings)
    except PathSandboxError:
        return None

    # 文件路径 → 所在目录；目录路径 → 自身
    if _looks_like_file_name(resolved.name):
        focus_path = resolved.parent
    else:
        focus_path = resolved

    try:
        rel = focus_path.relative_to(root)
    except ValueError:
        return None
    parts = [p for p in rel.parts if p not in {".", ""}]
    if not parts:
        return "."
    return "/".join(parts)


def focus_rel_after_tool_round(
    *,
    prior_messages: list,
    tool_messages: list,
    workspace: Path | None = None,
    settings: Settings | None = None,
) -> str | None:
    """
    N2：根据本轮 ToolMessage，取最后一次成功文件/shell 工具的焦点目录。

    无可用更新时返回 None（调用方保持原 focus）。
    """
    from langchain_core.messages import AIMessage, ToolMessage

    id_to_call: dict[str, tuple[str, dict]] = {}
    for m in prior_messages or []:
        if not isinstance(m, AIMessage):
            continue
        for tc in getattr(m, "tool_calls", None) or []:
            if not isinstance(tc, dict):
                continue
            tid = str(tc.get("id") or "").strip()
            tname = str(tc.get("name") or "").strip()
            targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            if tid and tname:
                id_to_call[tid] = (tname, targs)

    latest: str | None = None
    for msg in tool_messages or []:
        if not isinstance(msg, ToolMessage):
            continue
        name = str(getattr(msg, "name", "") or "").strip()
        if name not in _FOCUS_TOOL_NAMES:
            continue
        if not tool_result_looks_successful(str(msg.content or "")):
            continue
        tid = str(getattr(msg, "tool_call_id", "") or "").strip()
        args: dict = {}
        if tid and tid in id_to_call:
            _n, args = id_to_call[tid]
            name = _n or name
        focus = focus_rel_from_tool_args(
            name, args, workspace=workspace, settings=settings
        )
        if focus is not None:
            latest = focus
    return latest
