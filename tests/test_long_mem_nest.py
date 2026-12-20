"""LONG-MEM-NEST N0/N1：祖先链解析 + 按需分层加载进 reason 块。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from app.context.long_mem import LongMemory, render_agent_md
from app.context.long_mem.nest import (
    focus_rel_after_tool_round,
    focus_rel_from_tool_args,
    load_agent_md_layers,
    normalize_focus_rel,
    resolve_agent_md_abs_paths,
    resolve_agent_md_chain,
)
from app.graph.nodes import make_reason_node
from app.tools.local_tools import terminate
from tests.test_phase1_manus_graph import ScriptedChatModel


def test_normalize_focus_rel():
    assert normalize_focus_rel(None) == "."
    assert normalize_focus_rel("") == "."
    assert normalize_focus_rel("./") == "."
    assert normalize_focus_rel("pkg/auth/") == "pkg/auth"


def test_n0_chain_root_only(tmp_path: Path):
    assert resolve_agent_md_chain(tmp_path, ".") == ("agent.md",)
    assert resolve_agent_md_chain(tmp_path, "") == ("agent.md",)


def test_n0_chain_nested_dirs(tmp_path: Path):
    chain = resolve_agent_md_chain(tmp_path, "pkg/auth")
    assert chain == (
        "agent.md",
        "pkg/agent.md",
        "pkg/auth/agent.md",
    )


def test_n0_chain_file_focus_uses_parent_dir(tmp_path: Path):
    chain = resolve_agent_md_chain(tmp_path, "pkg/auth/foo.py")
    assert chain == (
        "agent.md",
        "pkg/agent.md",
        "pkg/auth/agent.md",
    )


def test_n0_escape_falls_back_to_root(tmp_path: Path):
    assert resolve_agent_md_chain(tmp_path, "../outside") == ("agent.md",)
    assert resolve_agent_md_chain(tmp_path, "/etc/passwd") == ("agent.md",)


def test_n0_does_not_require_files_on_disk(tmp_path: Path):
    """路径链不依赖文件是否存在（N0 只算该读谁）。"""
    chain = resolve_agent_md_chain(tmp_path, "a/b/c")
    assert chain[-1] == "a/b/c/agent.md"
    assert not (tmp_path / "a").exists()


def test_n0_only_existing_filters(tmp_path: Path):
    (tmp_path / "agent.md").write_text("# root\n", encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "agent.md").write_text("# pkg\n", encoding="utf-8")
    # auth 层不建文件
    (tmp_path / "pkg" / "auth").mkdir()
    abs_paths = resolve_agent_md_abs_paths(
        tmp_path, "pkg/auth", only_existing=True
    )
    rels = [p.relative_to(tmp_path).as_posix() for p in abs_paths]
    assert rels == ["agent.md", "pkg/agent.md"]


def _write_rule(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_agent_md(human=f"- {body}"), encoding="utf-8")


def test_n1_load_layers_skips_missing_and_off_chain(tmp_path: Path):
    _write_rule(tmp_path / "agent.md", "root-rule")
    _write_rule(tmp_path / "pkg" / "agent.md", "pkg-rule")
    _write_rule(tmp_path / "other" / "agent.md", "other-rule")

    layers_root = load_agent_md_layers(tmp_path, ".")
    assert [x.rel_path for x in layers_root] == ["agent.md"]
    assert "root-rule" in layers_root[0].rules_text
    assert "pkg-rule" not in layers_root[0].rules_text

    layers_pkg = load_agent_md_layers(tmp_path, "pkg")
    assert [x.rel_path for x in layers_pkg] == ["agent.md", "pkg/agent.md"]
    assert "pkg-rule" in layers_pkg[1].rules_text
    # 兄弟目录 other 不在链上
    assert all("other-rule" not in x.rules_text for x in layers_pkg)


def test_n1_format_reason_block_segments_by_path(tmp_path: Path):
    _write_rule(tmp_path / "agent.md", "root-rule")
    _write_rule(tmp_path / "pkg" / "auth" / "agent.md", "auth-rule")
    mem = LongMemory()
    mem.refresh(tmp_path)

    only_root = mem.format_reason_block(tmp_path, focus=".", max_chars=2000)
    assert "[long_mem.rules]" in only_root
    assert "root-rule" in only_root
    assert "auth-rule" not in only_root
    assert "path=" not in only_root

    nested = mem.format_reason_block(tmp_path, focus="pkg/auth", max_chars=4000)
    assert nested.startswith("[long_mem]")
    assert "path=agent.md" in nested
    assert "path=pkg/auth/agent.md" in nested
    assert "root-rule" in nested
    assert "auth-rule" in nested


def test_n2_focus_rel_from_read_file(tmp_path: Path):
    assert focus_rel_from_tool_args("read_file", {"path": "pkg/a.py"}, workspace=tmp_path) == "pkg"
    assert focus_rel_from_tool_args("list_dir", {"path": "pkg/auth"}, workspace=tmp_path) == "pkg/auth"
    assert focus_rel_from_tool_args(
        "run_shell", {"working_directory": "pkg"}, workspace=tmp_path
    ) == "pkg"
    assert focus_rel_from_tool_args("read_file", {"path": "../x"}, workspace=tmp_path) is None


def test_n2_focus_after_successful_tool_round(tmp_path: Path):
    prior = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "read_file",
                    "args": {"path": "pkg/auth/x.py"},
                    "id": "c1",
                    "type": "tool_call",
                }
            ],
        )
    ]
    tools = [
        ToolMessage(content="ok file body", name="read_file", tool_call_id="c1"),
    ]
    assert (
        focus_rel_after_tool_round(
            prior_messages=prior,
            tool_messages=tools,
            workspace=tmp_path,
        )
        == "pkg/auth"
    )


def test_n2_focus_skips_failed_tool(tmp_path: Path):
    prior = [
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "read_file",
                    "args": {"path": "pkg/a.py"},
                    "id": "c1",
                    "type": "tool_call",
                }
            ],
        )
    ]
    tools = [
        ToolMessage(content="Error: not found", name="read_file", tool_call_id="c1"),
    ]
    assert (
        focus_rel_after_tool_round(
            prior_messages=prior,
            tool_messages=tools,
            workspace=tmp_path,
        )
        is None
    )


def test_n2_reason_uses_state_focus(tmp_path: Path, monkeypatch):
    """reason 读取 state.long_mem_focus_dir，注入子目录规则。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("LONG_MEM_PROMPT_MAX_CHARS", "4000")
    from app.config import get_settings
    from app.context.long_mem import get_long_memory

    get_settings.cache_clear()
    try:
        _write_rule(tmp_path / "agent.md", "root-rule")
        _write_rule(tmp_path / "pkg" / "agent.md", "pkg-rule")
        get_long_memory().refresh(tmp_path)

        captured: list[str] = []

        class _Cap(ScriptedChatModel):
            def _generate(self, messages, stop=None, **kwargs):
                for m in messages:
                    if getattr(m, "type", "") == "human" or m.__class__.__name__ == "HumanMessage":
                        captured.append(str(m.content))
                return super()._generate(messages, stop=stop, **kwargs)

        model = _Cap(
            responses=[
                AIMessage(
                    content="done",
                    tool_calls=[
                        {
                            "name": "terminate",
                            "args": {"outcome": "success", "reason": "ok"},
                            "id": "t1",
                            "type": "tool_call",
                        }
                    ],
                )
            ]
        )
        reason = make_reason_node(model, [terminate])
        reason(
            {
                "messages": [],
                "max_steps": 3,
                "step": 0,
                "status": "running",
                "step_logs": [],
                "final_answer": "",
                "end_reason": "",
                "plan": [],
                "plan_skipped": True,
                "plan_step_index": 0,
                "long_mem_focus_dir": "pkg",
            }
        )
        blob = "\n".join(captured)
        assert "pkg-rule" in blob
        assert "path=pkg/agent.md" in blob
    finally:
        get_settings.cache_clear()
        get_long_memory().invalidate()
