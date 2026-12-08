"""S1+S2：工具分类、路径冲突、切批。"""

from __future__ import annotations

from pathlib import Path

from app.tools.tool_batch_scheduler import (
    ToolKind,
    can_parallel,
    classify_tool_call,
    classify_tool_name,
    extract_paths,
    normalize_paths,
    paths_conflict,
    plan_batches,
)


def test_classify_tool_name_matrix():
    """各类工具名映射到正确 ToolKind。"""
    assert classify_tool_name("read_file") == ToolKind.READ
    assert classify_tool_name("list_dir") == ToolKind.READ
    assert classify_tool_name("grep") == ToolKind.READ
    assert classify_tool_name("semantic_search") == ToolKind.SEARCH
    assert classify_tool_name("explore_codebase") == ToolKind.SEARCH
    assert classify_tool_name("write_file") == ToolKind.WRITE
    assert classify_tool_name("str_replace") == ToolKind.WRITE
    assert classify_tool_name("run_shell") == ToolKind.SHELL
    assert classify_tool_name("terminate") == ToolKind.CONTROL
    assert classify_tool_name("mcp_call") == ToolKind.MCP
    assert classify_tool_name("mystery_plugin") == ToolKind.UNKNOWN


def test_extract_paths_write_read_grep():
    """写/读/grep 抽取 path；shell 不解析 command。"""
    assert extract_paths("write_file", {"path": "a/b.txt", "content": "x"}) == ["a/b.txt"]
    assert extract_paths("list_dir", {"path": "dogfood_frontend/new_ui"}) == [
        "dogfood_frontend/new_ui"
    ]
    assert extract_paths("grep", {"pattern": "foo", "path": "src"}) == ["src"]
    assert extract_paths("run_shell", {"command": "rm -rf /tmp/x"}) == []
    assert extract_paths("terminate", {"outcome": "success"}) == []


def test_extract_paths_search_empty_or_optional():
    """检索无 path 时为空；有 path 则抽出。"""
    assert extract_paths("semantic_search", {"query": "auth"}) == []
    assert extract_paths("semantic_search", {"query": "x", "path": "app"}) == ["app"]


def test_normalize_paths_ok_and_escape(tmp_path: Path):
    """根内 resolve 成功；逃逸进 unresolved。"""
    (tmp_path / "ok.txt").write_text("h", encoding="utf-8")
    resolved, unresolved = normalize_paths(["ok.txt", "../outside"], root=tmp_path)
    assert len(resolved) == 1
    assert resolved[0] == (tmp_path / "ok.txt").resolve()
    assert unresolved == ("../outside",)


def test_classify_tool_call_write(tmp_path: Path):
    """write_file 完整分类含 resolved。"""
    c = classify_tool_call(
        "write_file",
        {"path": "new_ui/stream.html", "content": "<html/>"},
        root=tmp_path,
    )
    assert c.kind == ToolKind.WRITE
    assert c.raw_paths == ("new_ui/stream.html",)
    assert len(c.resolved_paths) == 1
    assert c.unresolved_paths == ()
    assert c.broad_read is False


def test_classify_tool_call_search_broad():
    """无路径的 semantic_search → broad_read。"""
    c = classify_tool_call("semantic_search", {"query": "hitl"})
    assert c.kind == ToolKind.SEARCH
    assert c.broad_read is True
    assert c.raw_paths == ()


def test_classify_tool_call_unresolved_escape(tmp_path: Path):
    """出逃路径记入 unresolved。"""
    c = classify_tool_call(
        "read_file",
        {"path": "../../etc/passwd"},
        root=tmp_path,
    )
    assert c.kind == ToolKind.READ
    assert c.resolved_paths == ()
    assert c.unresolved_paths == ("../../etc/passwd",)


# ---- S2 ----


def test_paths_conflict_same_and_parent(tmp_path: Path):
    """同路径、父子目录视为冲突；无关路径不冲突。"""
    f = (tmp_path / "ui" / "a.html").resolve()
    d = (tmp_path / "ui").resolve()
    other = (tmp_path / "other" / "b.txt").resolve()
    f.parent.mkdir(parents=True, exist_ok=True)
    other.parent.mkdir(parents=True, exist_ok=True)
    assert paths_conflict(f, f) is True
    assert paths_conflict(f, d) is True
    assert paths_conflict(d, f) is True
    assert paths_conflict(f, other) is False


def test_can_parallel_writes_and_list(tmp_path: Path):
    """不同文件两写可并行；写与 list 父目录不可。"""
    w1 = classify_tool_call(
        "write_file", {"path": "ui/f.html", "content": "a"}, root=tmp_path
    )
    w2 = classify_tool_call(
        "write_file", {"path": "ui/g.html", "content": "b"}, root=tmp_path
    )
    listing = classify_tool_call("list_dir", {"path": "ui"}, root=tmp_path)
    assert can_parallel(w1, w2) is True
    assert can_parallel(w1, listing) is False


def test_can_parallel_shell_isolates(tmp_path: Path):
    """shell 与任意其它不可并行。"""
    sh = classify_tool_call("run_shell", {"command": "echo 1"}, root=tmp_path)
    rd = classify_tool_call("read_file", {"path": "a.txt"}, root=tmp_path)
    assert can_parallel(sh, rd) is False


def test_plan_batches_dogfood_shape(tmp_path: Path):
    """DOGFOOD 形：两写可同批，list 父目录进下一批。"""
    calls = [
        {"name": "write_file", "args": {"path": "ui/f.html", "content": "a"}, "id": "1"},
        {"name": "write_file", "args": {"path": "ui/g.html", "content": "b"}, "id": "2"},
        {"name": "list_dir", "args": {"path": "ui"}, "id": "3"},
    ]
    batches = plan_batches(calls, root=tmp_path)
    assert len(batches) >= 2
    assert [c["id"] for c in batches[0]] == ["1", "2"]
    assert [c["id"] for c in batches[1]] == ["3"]


def test_plan_batches_three_reads_one_batch(tmp_path: Path):
    """仅多读 → 单批。"""
    calls = [
        {"name": "read_file", "args": {"path": "a.txt"}},
        {"name": "read_file", "args": {"path": "b.txt"}},
        {"name": "list_dir", "args": {"path": "."}},
    ]
    batches = plan_batches(calls, root=tmp_path)
    assert len(batches) == 1
    assert len(batches[0]) == 3


def test_plan_batches_same_file_writes_serial(tmp_path: Path):
    """同文件双写 → 两批。"""
    calls = [
        {"name": "write_file", "args": {"path": "x.txt", "content": "1"}},
        {"name": "write_file", "args": {"path": "x.txt", "content": "2"}},
    ]
    batches = plan_batches(calls, root=tmp_path)
    assert len(batches) == 2


def test_plan_batches_shell_then_read(tmp_path: Path):
    """shell 与 read 分批。"""
    calls = [
        {"name": "run_shell", "args": {"command": "echo hi"}},
        {"name": "read_file", "args": {"path": "a.txt"}},
    ]
    batches = plan_batches(calls, root=tmp_path)
    assert len(batches) == 2
