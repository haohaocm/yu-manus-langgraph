"""LONG-MEM V0：路径常量、分区约定、只读 load（无 LLM / 不改图）。"""

from pathlib import Path

from app.config import Settings
from app.context.long_mem import (
    AGENT_MD_FILENAME,
    PREFERENCES_MD_FILENAME,
    SECTION_AUTO,
    SECTION_HUMAN,
    agent_md_path,
    ensure_agent_md_skeleton,
    load_long_mem,
    parse_agent_md_sections,
    preferences_md_path,
    render_agent_md,
)
from app.tools.path_sandbox import get_workspace_root


def test_filenames_and_paths_under_workspace(tmp_path: Path):
    """文件名固定；路径落在给定工作根下。"""
    assert AGENT_MD_FILENAME == "agent.md"
    assert PREFERENCES_MD_FILENAME == "preferences.md"
    assert agent_md_path(tmp_path) == tmp_path.resolve() / "agent.md"
    assert preferences_md_path(tmp_path) == tmp_path.resolve() / "preferences.md"


def test_agent_md_path_uses_settings_workspace(tmp_path: Path):
    """未显式传 workspace 时走 get_workspace_root(Settings)。"""
    s = Settings(workspace_root=str(tmp_path))
    root = get_workspace_root(s)
    assert agent_md_path(root) == root / "agent.md"


def test_parse_and_render_human_auto_roundtrip():
    """Human/Auto 分区解析与渲染可往返。"""
    text = render_agent_md(
        preamble="# Agent rules\n\nnote",
        human="- Use pytest",
        auto="- Never commit secrets",
    )
    assert f"## {SECTION_HUMAN}" in text
    assert f"## {SECTION_AUTO}" in text
    sec = parse_agent_md_sections(text)
    assert "Use pytest" in sec.human
    assert "Never commit secrets" in sec.auto
    assert "note" in sec.preamble


def test_skeleton_has_both_sections():
    """空骨架含 Human / Auto。"""
    sk = ensure_agent_md_skeleton()
    assert "## Human" in sk
    assert "## Auto" in sk


def test_load_long_mem_missing_files(tmp_path: Path):
    """缺文件时不报错，exists=False，正文空。"""
    snap = load_long_mem(tmp_path)
    assert snap.workspace_root == tmp_path.resolve()
    assert snap.agent_md_exists is False
    assert snap.preferences_md_exists is False
    assert snap.agent_raw == ""
    assert snap.preferences_raw == ""
    assert snap.rules_text == ""


def test_load_long_mem_reads_sections(tmp_path: Path):
    """存在 agent.md / preferences.md 时读入并解析分区。"""
    (tmp_path / "agent.md").write_text(
        render_agent_md(human="- h1", auto="- a1"),
        encoding="utf-8",
    )
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n- Prefer concise Chinese replies\n",
        encoding="utf-8",
    )
    snap = load_long_mem(tmp_path)
    assert snap.agent_md_exists
    assert snap.preferences_md_exists
    assert "h1" in snap.agent_sections.human
    assert "a1" in snap.agent_sections.auto
    assert "concise Chinese" in snap.preferences_raw
    assert "h1" in snap.rules_text and "a1" in snap.rules_text
