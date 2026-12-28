"""S5-T4 EDIT-AB 验收：仅切换 diff hint、首次失败后下一次改对率、额外读文件计数、零触发标证据不足。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, ToolMessage

from evals.eng.edit_ab import (
    EditAbFixedConfig,
    analyze_edit_trace,
    run_edit_ab_experiment,
)


def _tc(name: str, cid: str, **args) -> dict:
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


def _trace_with_hint_recovered() -> list:
    """首次 str_replace 失败触发 ; mismatch: 提示后，不需重读，下一次修改直接改对。"""
    return [
        AIMessage(content="", tool_calls=[_tc("str_replace", "c1", path="a.py", old="x", new="y")]),
        ToolMessage(
            content="error: old text not found in a.py; call read_file first; mismatch: old starts at file line 3; line 2 differs",
            name="str_replace",
            tool_call_id="c1",
        ),
        AIMessage(content="", tool_calls=[_tc("str_replace", "c2", path="a.py", old="x1", new="y1")]),
        ToolMessage(
            content="ok path=a.py bytes=40 replacements=1 backup=none sha=abc",
            name="str_replace",
            tool_call_id="c2",
        ),
    ]


def _trace_without_hint_needs_reread_and_fails_next() -> list:
    """无断点提示：首次失败后多读一次文件，第二次编辑仍失败，第三次才成功。"""
    return [
        AIMessage(content="", tool_calls=[_tc("str_replace", "c1", path="a.py", old="x", new="y")]),
        ToolMessage(
            content="error: old text not found in a.py; call read_file first; closest line 3: 'x1'",
            name="str_replace",
            tool_call_id="c1",
        ),
        AIMessage(content="", tool_calls=[_tc("read_file", "r2", path="a.py")]),
        ToolMessage(content="path=a.py sha=111\nx1\n", name="read_file", tool_call_id="r2"),
        AIMessage(content="", tool_calls=[_tc("str_replace", "c2", path="a.py", old="wrong", new="y1")]),
        ToolMessage(
            content="error: old text not found in a.py; call read_file first",
            name="str_replace",
            tool_call_id="c2",
        ),
        AIMessage(content="", tool_calls=[_tc("str_replace", "c3", path="a.py", old="x1", new="y1")]),
        ToolMessage(
            content="ok path=a.py bytes=40 replacements=1 backup=none sha=abc",
            name="str_replace",
            tool_call_id="c3",
        ),
    ]


def test_edit_ab_reports_triggers_next_edit_fix_rate_and_extra_reads() -> None:
    """固定本地/转义/先读配置，仅切 diff_hint；精确统计触发数、下一改修复率与额外读文件次数。"""
    def _exec(tid: str, rep: int, diff_hint_enabled: bool, cfg: EditAbFixedConfig):
        assert cfg.llm_profile == "local"
        assert cfg.str_replace_unescape_enabled is True
        assert cfg.read_before_edit_enabled is True
        if diff_hint_enabled:
            return _trace_with_hint_recovered(), True
        return _trace_without_hint_needs_reread_and_fails_next(), (rep == 1)

    report = run_edit_ab_experiment(
        ["kv_ttl_expiry", "dag_cycle_detect"],
        _exec,
        fixed_config=EditAbFixedConfig(repeats=3),
    )
    assert report["hint_on"]["runs"] == 6
    assert report["hint_off"]["runs"] == 6
    assert report["hint_on"]["hint_triggers"] == 6
    assert report["hint_on"]["next_edit_fix_rate"] == 1.0
    assert report["hint_on"]["extra_read_calls_total"] == 0

    assert report["hint_off"]["hint_triggers"] == 0
    assert report["hint_off"]["next_edit_fix_rate"] == 0.0
    assert report["hint_off"]["extra_read_calls_total"] == 6
    assert report["verdict"] == "hint_beneficial"


def test_edit_ab_marks_insufficient_evidence_when_zero_triggers() -> None:
    """若整个实验过程中一次断点提示都未触发，必须显式标为 insufficient_evidence。"""
    clean_trace = [
        AIMessage(content="", tool_calls=[_tc("str_replace", "c1", path="a.py", old="x1", new="y1")]),
        ToolMessage(content="ok path=a.py bytes=10 replacements=1 backup=none sha=abc", name="str_replace", tool_call_id="c1"),
    ]
    assert analyze_edit_trace(clean_trace)["hint_triggers"] == 0

    report = run_edit_ab_experiment(
        ["kv_ttl_expiry"],
        lambda tid, rep, hint, cfg: (clean_trace, True),
        fixed_config=EditAbFixedConfig(repeats=2),
    )
    assert report["hint_on"]["hint_triggers"] == 0
    assert report["verdict"] == "insufficient_evidence"
