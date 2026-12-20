"""LONG-MEM-AGENTS-ALIAS：只读发现别名文件并合并进 [long_mem]。"""

from __future__ import annotations

from pathlib import Path

from app.config import Settings, get_settings
from app.context.long_mem.alias import (
    dedupe_alias_text,
    load_workspace_alias_files,
    resolve_alias_path,
)
from app.context.long_mem.layout import render_agent_md
from app.context.long_mem.store import LongMemory
from app.prompts import is_reason_control_human


def test_resolve_claude_case_insensitive(tmp_path: Path):
    """Windows 下 claude.md 也能按 CLAUDE.md 找到。"""
    (tmp_path / "claude.md").write_text("use ruff\n", encoding="utf-8")
    found = resolve_alias_path(tmp_path, "CLAUDE.md")
    assert found is not None
    assert found.is_file()
    assert "ruff" in found.read_text(encoding="utf-8")


def test_load_only_agents(tmp_path: Path):
    """仅有 AGENTS.md 时能读出正文。"""
    (tmp_path / "AGENTS.md").write_text("- Always run pytest\n", encoding="utf-8")
    files = load_workspace_alias_files(tmp_path)
    assert len(files) == 1
    assert files[0].canonical_name == "AGENTS.md"
    assert "pytest" in files[0].text


def test_load_only_claude(tmp_path: Path):
    """仅有 CLAUDE.md 时能读出正文。"""
    (tmp_path / "CLAUDE.md").write_text("Prefer small diffs\n", encoding="utf-8")
    files = load_workspace_alias_files(tmp_path)
    assert len(files) == 1
    assert files[0].canonical_name == "CLAUDE.md"
    assert "small diffs" in files[0].text


def test_load_missing_aliases_empty(tmp_path: Path):
    """工作根没有别名文件 → 空元组，不创建文件。"""
    files = load_workspace_alias_files(tmp_path)
    assert files == ()
    assert not (tmp_path / "AGENTS.md").exists()
    assert not (tmp_path / "CLAUDE.md").exists()


def test_does_not_scan_subdir_claude(tmp_path: Path):
    """子目录 CLAUDE.md 本刀不加载。"""
    nested = tmp_path / "pkg"
    nested.mkdir()
    (nested / "CLAUDE.md").write_text("nested-only\n", encoding="utf-8")
    files = load_workspace_alias_files(tmp_path)
    assert files == ()


def test_dedupe_drops_lines_already_in_agent_md():
    """与 agent.md 重复的别名行丢掉。"""
    cleaned = dedupe_alias_text(
        "- Must use pytest\n- Extra alias rule\n",
        "- Must use pytest\n",
    )
    assert "Must use pytest" not in cleaned
    assert "Extra alias rule" in cleaned


def test_format_only_agents_visible(tmp_path: Path):
    """仅有 AGENTS.md 时 reason 块含约定正文。"""
    (tmp_path / "AGENTS.md").write_text("- Foreign repo rule\n", encoding="utf-8")
    mem = LongMemory()
    mem.refresh(tmp_path)
    block = mem.format_reason_block(
        tmp_path,
        max_chars=2000,
        settings=Settings(long_mem_alias_enabled=True, long_mem_prompt_max_chars=2000),
    )
    assert block.startswith("[long_mem]")
    assert "[long_mem.alias" in block
    assert "Foreign repo rule" in block
    assert is_reason_control_human(block)


def test_format_agent_md_before_alias(tmp_path: Path):
    """与 agent.md 并存时，本仓规则出现在别名之前。"""
    (tmp_path / "agent.md").write_text(
        render_agent_md(human="- Local human rule"),
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text("- Alias only rule\n", encoding="utf-8")
    mem = LongMemory()
    mem.refresh(tmp_path)
    block = mem.format_reason_block(
        tmp_path,
        max_chars=4000,
        settings=Settings(long_mem_alias_enabled=True),
    )
    i_local = block.find("Local human rule")
    i_alias = block.find("Alias only rule")
    assert i_local >= 0 and i_alias >= 0
    assert i_local < i_alias
    assert "[long_mem.rules]" in block


def test_format_alias_truncated(tmp_path: Path):
    """很长别名仍服从 max_chars。"""
    (tmp_path / "CLAUDE.md").write_text("Z" * 800, encoding="utf-8")
    mem = LongMemory()
    mem.refresh(tmp_path)
    block = mem.format_reason_block(
        tmp_path,
        max_chars=120,
        settings=Settings(long_mem_alias_enabled=True),
    )
    assert block.startswith("[long_mem]")
    assert len(block) <= 120


def test_format_alias_switch_off(tmp_path: Path):
    """开关关闭时不注入别名。"""
    (tmp_path / "AGENTS.md").write_text("- Hidden alias\n", encoding="utf-8")
    mem = LongMemory()
    mem.refresh(tmp_path)
    block = mem.format_reason_block(
        tmp_path,
        max_chars=2000,
        settings=Settings(long_mem_alias_enabled=False),
    )
    assert block == ""
    assert "Hidden alias" not in block


def test_remember_does_not_write_alias_files(tmp_path: Path, monkeypatch):
    """记住规则仍只写 agent.md，不改别名文件。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    try:
        alias = tmp_path / "CLAUDE.md"
        alias.write_text("keep-me\n", encoding="utf-8")
        mem = LongMemory()
        mem.append_auto_rules(["new local rule"], tmp_path)
        assert alias.read_text(encoding="utf-8") == "keep-me\n"
        agent = (tmp_path / "agent.md").read_text(encoding="utf-8")
        assert "new local rule" in agent
    finally:
        get_settings.cache_clear()
