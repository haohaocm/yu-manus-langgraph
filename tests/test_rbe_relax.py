"""S5-T3 RBE-RELAX 验收：默认关闭、唯一精确命中放行、重复/旧指纹/覆盖写/并发改写必拒、配对决策门禁。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from app.config import Settings
from app.tools.file_fingerprint import fingerprint_file
from app.tools.fs_write import str_replace_safe
from app.tools.read_before_edit import BLOCK_PREFIX, STALE_MARKER, block_unread_edits
from evals.eng.rbe_relax_ab import RbePairSample, evaluate_rbe_relax_ab


def _call(name: str, cid: str, **args) -> dict:
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


def test_rbe_relax_default_off_keeps_strict_blocking(tmp_path: Path) -> None:
    """试验开关默认关闭，未读过的 str_replace 即使唯一命中也必须被拦截。"""
    f = tmp_path / "a.py"
    f.write_text("x = 1\ny = 2\n", encoding="utf-8")

    s = Settings()
    assert s.read_before_edit_relax_unique_str_replace is False

    ai = AIMessage(content="", tool_calls=[_call("str_replace", "c1", path="a.py", old="x = 1", new="x = 10")])
    _, blocked, paths = block_unread_edits({"messages": [ai]}, turn_messages=[ai], root=tmp_path, settings=s)
    assert paths == ["a.py"]
    assert len(blocked) == 1 and blocked[0].content.startswith(BLOCK_PREFIX)


def test_rbe_relax_allows_unique_exact_str_replace_but_blocks_duplicate_write_and_stale(tmp_path: Path) -> None:
    """开启后仅放行未读过且唯一精确命中的 str_replace；重复命中、write_file、已读后变化一律拦截。"""
    f = tmp_path / "mod.py"
    f.write_text("alpha = 1\nbeta = 1\ngamma = 2\n", encoding="utf-8")
    s_relax = Settings(read_before_edit_relax_unique_str_replace=True)

    # 1. 唯一精确命中 str_replace -> 放行，且随后写入成功
    ai_unique = AIMessage(
        content="",
        tool_calls=[_call("str_replace", "c1", path="mod.py", old="gamma = 2", new="gamma = 3")],
    )
    _, blocked1, paths1 = block_unread_edits(
        {"messages": [ai_unique]}, turn_messages=[ai_unique], root=tmp_path, settings=s_relax
    )
    assert blocked1 == [] and paths1 == []
    res = str_replace_safe("mod.py", "gamma = 2", "gamma = 3", root=tmp_path, settings=s_relax)
    assert res.startswith("ok ")
    assert "gamma = 3" in f.read_text(encoding="utf-8")

    # 2. 重复命中（"= 1" 出现 2 次）-> 必须拦截，不得误改
    ai_dup = AIMessage(
        content="",
        tool_calls=[_call("str_replace", "c2", path="mod.py", old="= 1", new="= 9")],
    )
    _, blocked2, paths2 = block_unread_edits(
        {"messages": [ai_dup]}, turn_messages=[ai_dup], root=tmp_path, settings=s_relax
    )
    assert paths2 == ["mod.py"]
    assert "found 2" in blocked2[0].content

    # 3. write_file 覆盖写 -> 仍然强制先读
    ai_write = AIMessage(
        content="",
        tool_calls=[_call("write_file", "c3", path="mod.py", content="alpha = 9\n")],
    )
    _, blocked3, paths3 = block_unread_edits(
        {"messages": [ai_write]}, turn_messages=[ai_write], root=tmp_path, settings=s_relax
    )
    assert paths3 == ["mod.py"] and blocked3[0].content.startswith(BLOCK_PREFIX)

    # 4. 已读过但文件被外部修改（旧指纹）-> 即使开启 RBE-RELAX 也必须按 stale 拦截
    old_sha = fingerprint_file(f)
    read_ai = AIMessage(content="", tool_calls=[_call("read_file", "r1", path="mod.py")])
    read_tm = ToolMessage(content=f"path=mod.py sha={old_sha}\nalpha = 1\n", name="read_file", tool_call_id="r1")
    f.write_text("alpha = 1\nbeta = 1\ngamma = 999\n", encoding="utf-8")  # 外部改写
    ai_stale = AIMessage(
        content="",
        tool_calls=[_call("str_replace", "c4", path="mod.py", old="gamma = 999", new="gamma = 0")],
    )
    _, blocked4, paths4 = block_unread_edits(
        {"messages": [read_ai, read_tm, ai_stale]},
        turn_messages=[read_ai, read_tm, ai_stale],
        root=tmp_path,
        settings=s_relax,
    )
    assert paths4 == ["mod.py"]
    assert STALE_MARKER in blocked4[0].content


def test_rbe_relax_blocks_concurrent_modification_before_write(tmp_path: Path) -> None:
    """预检放行与真实写入之间若文件被并发改写，写锁内指纹复核必须拦截并保持文件不被误改。"""
    f = tmp_path / "race.py"
    f.write_text("val = 1\nother = 2\n", encoding="utf-8")
    s_relax = Settings(read_before_edit_relax_unique_str_replace=True)

    ai = AIMessage(content="", tool_calls=[_call("str_replace", "c1", path="race.py", old="val = 1", new="val = 2")])
    _, blocked, _ = block_unread_edits({"messages": [ai]}, turn_messages=[ai], root=tmp_path, settings=s_relax)
    assert blocked == []

    # 模拟并发进程在放行与执行之间改写了该文件
    f.write_text("val = 1\nother = 999\n", encoding="utf-8")
    res = str_replace_safe("race.py", "val = 1", "val = 2", root=tmp_path, settings=s_relax)
    assert "concurrent modification detected" in res
    assert f.read_text(encoding="utf-8") == "val = 1\nother = 999\n"


def test_rbe_relax_paired_evaluation_gating() -> None:
    """配对统计只有步数下降且通过率不降才建议启用，任一退步均维持关闭。"""
    good = evaluate_rbe_relax_ab(
        [
            RbePairSample("t1", strict_steps=6, strict_passed=True, relaxed_steps=4, relaxed_passed=True),
            RbePairSample("t2", strict_steps=8, strict_passed=False, relaxed_steps=6, relaxed_passed=False),
        ]
    )
    assert good["should_enable"] is True
    assert good["avg_steps_delta"] == -2.0
    assert good["pass_rate_delta"] == 0.0

    worse_pass = evaluate_rbe_relax_ab(
        [
            RbePairSample("t1", strict_steps=6, strict_passed=True, relaxed_steps=4, relaxed_passed=False),
            RbePairSample("t2", strict_steps=6, strict_passed=True, relaxed_steps=4, relaxed_passed=True),
        ]
    )
    assert worse_pass["should_enable"] is False
    assert worse_pass["verdict"] == "reject_pass_rate_drop"
