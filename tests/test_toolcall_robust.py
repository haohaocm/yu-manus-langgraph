"""TOOLCALL-ROBUST：工具描述 / 提示词约束、漏成正文的 tool call 兜底。"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import SimpleChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import get_settings
from app.graph.nodes import make_reason_node, make_tools_node, route_after_reason
from app.graph.toolcall_fallback import parse_leaked_tool_calls
from app.prompts import NEXT_STEP_PROMPT, SUMMARIZE_PROMPT
from app.tools.fs_write import str_replace, write_file
from app.tools.local_tools import terminate
from evals.eng.runner import extract_metrics

_ALLOWED = {"str_replace", "write_file", "read_file", "terminate"}


def _leaked(name: str, args: dict) -> str:
    """拼一段合法的漏出 tool call 正文。"""
    return f'先改文件。\n<tool_call>\n{json.dumps({"name": name, "arguments": args}, ensure_ascii=False)}\n</tool_call>'


# 基线里真实出现过的坏 JSON：三引号转义不完整
_BROKEN = (
    '<tool_call>\n{"name": "str_replace", "arguments": {"path": "pager.py", '
    '"old": "def paginate(items, page_size):\\\\n    \\\\\\"""把 items", "new": "x"}}\n</tool_call>'
)


class _ScriptedModel(SimpleChatModel):
    """假模型：按顺序返回预设回复，并记录每次收到的消息列表。"""

    def __init__(self, responses: list[AIMessage], **kwargs: Any):
        super().__init__(**kwargs)
        object.__setattr__(self, "_responses", list(responses))
        object.__setattr__(self, "calls", [])

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _call(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> str:
        return ""

    def _generate(self, messages: list, stop: list[str] | None = None, **kwargs: Any) -> ChatResult:
        self.calls.append(list(messages))
        msg = self._responses.pop(0) if self._responses else AIMessage(content="done")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: list, **kwargs: Any):
        return self


def _reason_state() -> dict:
    """最小 reason 输入 state（edit 类型，工具不收紧）。"""
    return {
        "messages": [HumanMessage(content="修复 pager.py")],
        "step": 0,
        "max_steps": 5,
        "step_logs": [],
        "plan": [],
        "plan_skipped": True,
        "plan_step_index": 0,
        "rolling_summary": "",
        "summary_through_turn": -1,
        "summary_pending_rules": "",
        "summary_pending_turn_count": 0,
        "task_type": "edit",
        "query_rewrite_text": "修复 pager.py",
    }


def _env(monkeypatch, tmp_path, **extra: str) -> None:
    """离线环境：关 MCP / HITL / 长期记忆注入，工作区指向 tmp_path。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("MCP_ENABLED", "false")
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("CONTEXT_TOKEN_BUDGET", "0")
    monkeypatch.setenv("CRED_SCORE_ENABLED", "false")
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


_TOOLS = [write_file, str_replace, terminate]


def test_write_file_description_warns_full_replace() -> None:
    """write_file 描述写明整文件替换会删掉未写入的内容，并指向 str_replace。"""
    desc = write_file.description
    assert "anything not included in `content`" in desc
    assert "is deleted" in desc
    assert "str_replace" in desc
    assert "read_file" in desc


def test_str_replace_description_is_preferred_for_partial_edit() -> None:
    """str_replace 描述写明是修改/扩展已有文件的首选，old 需逐字复制。"""
    desc = str_replace.description
    assert "Preferred way to modify or extend an existing file" in desc
    assert "verbatim" in desc


def test_reason_prompt_tool_routing_rules() -> None:
    """reason 规则：往已有文件加函数用 str_replace；覆盖前须 read_file；JSON 转义说明。"""
    assert "Adding a function/class/field to an EXISTING file is a partial edit" in NEXT_STEP_PROMPT
    assert "DELETES everything not in `content`" in NEXT_STEP_PROMPT
    assert "only do it after `read_file`" in NEXT_STEP_PROMPT
    line = next(l for l in NEXT_STEP_PROMPT.splitlines() if l.startswith("11b."))
    assert "single `\\n` escape" in line
    assert "Never double-escape (`\\\\n`)" in line
    assert '`"""` is `\\"\\"\\"`' in line


def test_summarize_prompt_only_claims_ok_writes() -> None:
    """summarize 只陈述有 ok 写入结果支撑的修改；正文里的 <tool_call> 不算执行。"""
    assert "returned an `ok` result" in SUMMARIZE_PROMPT
    assert "<tool_call>" in SUMMARIZE_PROMPT
    assert "NOT an executed action" in SUMMARIZE_PROMPT


def test_extract_metrics_counts_truncated_outputs() -> None:
    """finish_reason=length 的 AI 消息计入 truncated_outputs。"""
    msgs = [
        AIMessage(content="a", response_metadata={"finish_reason": "length"}),
        AIMessage(content="b", response_metadata={"finish_reason": "stop"}),
        AIMessage(content="c"),
    ]
    assert extract_metrics(msgs)["truncated_outputs"] == 1


# ---------- T1：漏成正文兜底 ----------


def test_parse_valid_leaked_block() -> None:
    """合法的漏出块被解析成结构化 tool_call，并保留标签外的正文。"""
    r = parse_leaked_tool_calls(_leaked("str_replace", {"path": "a.py", "old": "x", "new": "y"}), _ALLOWED)
    assert r.ok
    assert r.tool_calls[0]["name"] == "str_replace"
    assert r.tool_calls[0]["args"] == {"path": "a.py", "old": "x", "new": "y"}
    assert r.tool_calls[0]["id"].startswith("call_fallback_")
    assert r.thought == "先改文件。"


def test_parse_tolerates_raw_newlines_and_string_arguments() -> None:
    """字符串里的真实换行（非严格 JSON）与 arguments 为 JSON 字符串都能解析。"""
    raw = '<tool_call>{"name": "write_file", "arguments": "{\\"path\\": \\"a.py\\", \\"content\\": \\"x = 1\\"}"}</tool_call>'
    assert parse_leaked_tool_calls(raw, _ALLOWED).tool_calls[0]["args"]["path"] == "a.py"
    raw2 = '<tool_call>{"name": "write_file", "arguments": {"path": "a.py", "content": "x = 1\ny = 2"}}</tool_call>'
    r2 = parse_leaked_tool_calls(raw2, _ALLOWED)
    assert r2.ok and r2.tool_calls[0]["args"]["content"] == "x = 1\ny = 2"


def test_parse_multiple_blocks() -> None:
    """一次回复里两个块都解析出来。"""
    text = _leaked("str_replace", {"path": "a.py", "old": "1", "new": "2"}) + "\n" + _leaked(
        "str_replace", {"path": "a.py", "old": "3", "new": "4"}
    )
    assert len(parse_leaked_tool_calls(text, _ALLOWED).tool_calls) == 2


def test_parse_rejects_broken_json_unknown_tool_and_truncation() -> None:
    """坏 JSON、未绑定的工具名、未闭合的块都判失败，并给出可回喂的原因。"""
    broken = parse_leaked_tool_calls(_BROKEN, _ALLOWED)
    assert not broken.ok and "invalid JSON" in broken.errors[0]
    unknown = parse_leaked_tool_calls(_leaked("rm_rf", {}), _ALLOWED)
    assert not unknown.ok and "not allowed" in unknown.errors[0]
    cut = parse_leaked_tool_calls('<tool_call>{"name": "write_file", "arguments": {"path": "a', _ALLOWED)
    assert not cut.ok and "truncated" in cut.errors[0]


def test_reason_recovers_valid_leak_and_routes_to_tools(monkeypatch, tmp_path) -> None:
    """漏出但合法：reason 直接转成 tool_calls，状态 running，路由到 tools，只调一次模型。"""
    _env(monkeypatch, tmp_path)
    try:
        model = _ScriptedModel([AIMessage(content=_leaked("str_replace", {"path": "a.py", "old": "1", "new": "2"}))])
        out = make_reason_node(model, _TOOLS)(_reason_state())
        ai = out["messages"][-1]
        assert out["status"] == "running"
        assert ai.tool_calls[0]["name"] == "str_replace"
        assert ai.additional_kwargs["toolcall_fallback"] == {"parsed": 1, "retries": 0}
        assert "<tool_call>" not in ai.content
        assert route_after_reason({**_reason_state(), **out, "messages": [ai]}) == "tools"
        assert len(model.calls) == 1
    finally:
        get_settings.cache_clear()


def test_reason_retries_broken_leak_then_succeeds(monkeypatch, tmp_path) -> None:
    """坏 JSON：回喂重试提示，第二次给出正常调用；中间回复不进 state。"""
    _env(monkeypatch, tmp_path)
    try:
        good = AIMessage(content="", tool_calls=[{"name": "str_replace", "args": {"path": "a.py", "old": "1", "new": "2"}, "id": "c1", "type": "tool_call"}])
        model = _ScriptedModel([AIMessage(content=_BROKEN), good])
        out = make_reason_node(model, _TOOLS)(_reason_state())
        assert out["status"] == "running"
        assert len(out["messages"]) == 1
        assert out["messages"][0].tool_calls[0]["id"] == "c1"
        assert out["messages"][0].additional_kwargs["toolcall_fallback"]["retries"] == 1
        assert len(model.calls) == 2
        retry_prompt = model.calls[1][-1]
        assert isinstance(retry_prompt, HumanMessage)
        assert "[toolcall_retry]" in retry_prompt.content and "NO tool was executed" in retry_prompt.content
        assert any("toolcall_fallback retry 1" in x for x in out["step_logs"])
    finally:
        get_settings.cache_clear()


def test_reason_gives_up_after_max_retries(monkeypatch, tmp_path) -> None:
    """一直是坏 JSON：重试 2 次后放弃，按纯文本结束（共调 3 次模型）。"""
    _env(monkeypatch, tmp_path)
    try:
        model = _ScriptedModel([AIMessage(content=_BROKEN) for _ in range(3)])
        out = make_reason_node(model, _TOOLS)(_reason_state())
        assert len(model.calls) == 3
        assert out["status"] != "running"
        assert out["messages"][-1].additional_kwargs["toolcall_fallback"] == {"parsed": 0, "retries": 2}
        assert any("gave up after 2 retries" in x for x in out["step_logs"])
    finally:
        get_settings.cache_clear()


def test_reason_fallback_switch_off(monkeypatch, tmp_path) -> None:
    """开关关闭：恢复旧行为，漏出文本直接当答复结束，不重试。"""
    _env(monkeypatch, tmp_path, TOOLCALL_FALLBACK_ENABLED="false")
    try:
        model = _ScriptedModel([AIMessage(content=_leaked("str_replace", {"path": "a.py", "old": "1", "new": "2"}))])
        out = make_reason_node(model, _TOOLS)(_reason_state())
        assert out["status"] != "running"
        assert not out["messages"][-1].tool_calls
        assert len(model.calls) == 1
    finally:
        get_settings.cache_clear()


def test_recovered_call_really_edits_file(monkeypatch, tmp_path) -> None:
    """端到端：兜底解析出的 str_replace 经 tools 节点真正改了文件（关读后改守卫，只验兜底解析）。"""
    _env(
        monkeypatch,
        tmp_path,
        TOOL_FAILURE_FEEDBACK_ENABLED="false",
        READ_BEFORE_EDIT_ENABLED="false",
    )
    try:
        (tmp_path / "pager.py").write_text("return total // page_size\n", encoding="utf-8")
        args = {"path": "pager.py", "old": "total // page_size", "new": "-(-total // page_size)"}
        model = _ScriptedModel([AIMessage(content=_leaked("str_replace", args))])
        r_out = make_reason_node(model, _TOOLS)(_reason_state())
        t_out = make_tools_node(_TOOLS)({**_reason_state(), **r_out, "status": "running"})
        tool_msgs = [m for m in t_out["messages"] if isinstance(m, ToolMessage)]
        assert str(tool_msgs[0].content).startswith("ok")
        assert (tmp_path / "pager.py").read_text(encoding="utf-8") == "return -(-total // page_size)\n"
    finally:
        get_settings.cache_clear()


# ---------- T2：写入守卫 ----------

from app.config import Settings  # noqa: E402
from app.tools.fs_write import str_replace_safe, write_text_safe  # noqa: E402

_ORIG = 'def title_case(s):\n    """首字母大写。"""\n    return s.title()\n'


def _py(tmp_path, text: str = _ORIG):
    """在 tmp_path 下建 textutils.py。"""
    p = tmp_path / "textutils.py"
    p.write_text(text, encoding="utf-8")
    return p


def test_write_file_rejects_syntax_error_and_keeps_file(tmp_path) -> None:
    """write_file 写入坏 Python：拒写、原文件不变、回喂行号与出错行。"""
    p = _py(tmp_path)
    bad = '"""简单统计。"\n\ndef mean(v):\n    return 1\n'
    out = write_text_safe("textutils.py", bad, root=tmp_path, backup=False)
    assert out.startswith("error: python syntax error in textutils.py line")
    assert "file left unchanged" in out
    assert p.read_text(encoding="utf-8") == _ORIG


def test_syntax_error_hint_for_literal_backslash_n(tmp_path) -> None:
    """出错行含字面量 \\n 时提示多转义了一层；新文件也不会被创建。"""
    bad = 'def f():\\n    return 1\n'
    out = write_text_safe("new_mod.py", bad, root=tmp_path, backup=False)
    assert "literal backslash-n" in out
    assert not (tmp_path / "new_mod.py").exists()


def test_write_file_rejects_removed_definitions(tmp_path) -> None:
    """覆盖已有 .py 时删掉了 title_case：拒写并点名；保留原定义再加新函数则通过。"""
    p = _py(tmp_path)
    only_new = "def slugify(s):\n    return s.lower()\n"
    out = write_text_safe("textutils.py", only_new, root=tmp_path, backup=False)
    assert out.startswith("error: write_file would remove existing definitions ['title_case']")
    assert p.read_text(encoding="utf-8") == _ORIG
    both = _ORIG + "\n\n" + only_new
    assert write_text_safe("textutils.py", both, root=tmp_path, backup=False).startswith("ok")
    assert "slugify" in p.read_text(encoding="utf-8")


def test_str_replace_rejects_new_syntax_error_but_allows_fixing_broken_file(tmp_path) -> None:
    """str_replace 把合法文件改坏则拒写；原文件本来就坏时允许分步修改。"""
    p = _py(tmp_path)
    out = str_replace_safe("textutils.py", "return s.title()", "return s.title(", root=tmp_path, backup=False)
    assert out.startswith("error: python syntax error")
    assert p.read_text(encoding="utf-8") == _ORIG

    broken = "def a(:\n    pass\ndef b(:\n    pass\n"
    q = tmp_path / "broken.py"
    q.write_text(broken, encoding="utf-8")
    step1 = str_replace_safe("broken.py", "def a(:", "def a():", root=tmp_path, backup=False)
    assert step1.startswith("ok")
    step2 = str_replace_safe("broken.py", "def b(:", "def b():", root=tmp_path, backup=False)
    assert step2.startswith("ok")
    assert q.read_text(encoding="utf-8") == "def a():\n    pass\ndef b():\n    pass\n"


def test_str_replace_can_remove_definitions(tmp_path) -> None:
    """str_replace 不做删定义检查（改名等合法场景）。"""
    p = _py(tmp_path)
    out = str_replace_safe("textutils.py", "def title_case(s):", "def to_title(s):", root=tmp_path, backup=False)
    assert out.startswith("ok")
    assert "to_title" in p.read_text(encoding="utf-8")


def test_guards_skip_non_python_and_can_be_disabled(tmp_path) -> None:
    """非 .py 文件不检查；两个开关关闭后恢复旧行为。"""
    assert write_text_safe("notes.md", '"""unclosed', root=tmp_path, backup=False).startswith("ok")
    p = _py(tmp_path)
    off = Settings(write_py_syntax_check=False, write_guard_removed_defs=False, workspace_root=str(tmp_path))
    assert write_text_safe("textutils.py", "def x(:\n", root=tmp_path, settings=off, backup=False).startswith("ok")
    assert p.read_text(encoding="utf-8") == "def x(:\n"


def test_extract_metrics_counts_guard_rejections() -> None:
    """评测指标统计两类拒写次数。"""
    msgs = [
        ToolMessage(content="error: python syntax error in a.py line 1: x", tool_call_id="1"),
        ToolMessage(content="error: write_file would remove existing definitions ['f'] from a.py", tool_call_id="2"),
        ToolMessage(content="ok path=a.py", tool_call_id="3"),
    ]
    m = extract_metrics(msgs)
    assert m["syntax_rejected"] == 1 and m["defs_rejected"] == 1 and m["tool_errors"] == 2


def test_extract_metrics_counts_fallback() -> None:
    """评测指标统计兜底解析出的调用数与重试次数。"""
    msgs = [
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}],
                  additional_kwargs={"toolcall_fallback": {"parsed": 1, "retries": 1}}),
        AIMessage(content="x", additional_kwargs={"toolcall_fallback": {"parsed": 0, "retries": 2}}),
    ]
    m = extract_metrics(msgs)
    assert m["fallback_parsed"] == 1 and m["fallback_retries"] == 3
