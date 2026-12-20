"""LONG-MEM-PRUNE P0：事后字面去重 Auto / preferences。"""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from app.context.long_mem.layout import render_agent_md
from datetime import date

from app.context.long_mem.prune import (
    detect_expired_lines,
    detect_line_conflicts,
    detect_misbucket_prefs,
    normalize_mem_line_key,
    prune_auto_rules,
    prune_preferences,
    prune_workspace_long_mem,
)
from app.context.long_mem.store import LongMemory, _format_auto_bullet


def test_normalize_mem_line_key_strips_date_and_case():
    """去重键忽略日期前缀与大小写。"""
    a = normalize_mem_line_key("- [2026-12-15] Run Pytest")
    b = normalize_mem_line_key("run pytest")
    assert a == b == "run pytest"


def test_prune_auto_removes_duplicate_bodies(tmp_path: Path):
    """Auto 区两行同正文不同日期 → 只留首次。"""
    auto = "\n".join(
        [
            "- [2026-12-14] 提交前必须跑 pytest",
            "- [2026-12-15] 提交前必须跑 pytest",
            "- [2026-12-15] 用 pathlib",
        ]
    )
    text = render_agent_md(
        preamble="# Agent rules",
        human="- 人手规则勿动",
        auto=auto,
    )
    (tmp_path / "agent.md").write_text(text, encoding="utf-8")

    kept, removed, rewritten = prune_auto_rules(tmp_path, dry_run=False)
    assert rewritten is True
    assert len(removed) == 1
    assert "提交前必须跑 pytest" in removed[0]
    assert len(kept) == 2

    raw = (tmp_path / "agent.md").read_text(encoding="utf-8")
    assert raw.count("提交前必须跑 pytest") == 1
    assert "人手规则勿动" in raw
    assert "pathlib" in raw


def test_prune_auto_dry_run_does_not_write(tmp_path: Path):
    """dry_run 报告将删行但不改文件。"""
    auto = "\n".join(
        [
            "- [2026-12-14] same rule",
            "- [2026-12-15] same rule",
        ]
    )
    text = render_agent_md(human="", auto=auto)
    path = tmp_path / "agent.md"
    path.write_text(text, encoding="utf-8")
    before = path.read_text(encoding="utf-8")

    kept, removed, rewritten = prune_auto_rules(tmp_path, dry_run=True)
    assert rewritten is False
    assert len(removed) == 1
    assert len(kept) == 1
    assert path.read_text(encoding="utf-8") == before


def test_prune_auto_ignores_human_duplicates(tmp_path: Path):
    """Human 区重复不进入 Auto prune。"""
    text = render_agent_md(
        human="- [2026-12-14] dup\n- [2026-12-15] dup",
        auto="- [2026-12-15] only-auto",
    )
    (tmp_path / "agent.md").write_text(text, encoding="utf-8")
    kept, removed, rewritten = prune_auto_rules(tmp_path)
    assert rewritten is False
    assert removed == []
    raw = (tmp_path / "agent.md").read_text(encoding="utf-8")
    assert raw.count("dup") == 2


def test_prune_preferences_dedupes(tmp_path: Path):
    """preferences.md 重复行被压掉。"""
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n"
        "- [2026-12-14] 用简洁的中文回复\n"
        "- [2026-12-15] 用简洁的中文回复\n"
        "- [2026-12-15] 任务完成请 terminate\n",
        encoding="utf-8",
    )
    kept, removed, rewritten = prune_preferences(tmp_path)
    assert rewritten is True
    assert len(removed) == 1
    assert len(kept) == 2
    text = (tmp_path / "preferences.md").read_text(encoding="utf-8")
    assert text.count("用简洁的中文回复") == 1
    assert "terminate" in text


def test_prune_workspace_and_longmemory_facade(tmp_path: Path):
    """汇总报告 + LongMemory.prune 门面 refresh。"""
    (tmp_path / "agent.md").write_text(
        render_agent_md(
            auto=(
                f"{_format_auto_bullet('规则甲')}\n"
                f"{_format_auto_bullet('规则甲')}"
            )
        ),
        encoding="utf-8",
    )
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n- [2026-12-15] p1\n- [2026-12-15] p1\n",
        encoding="utf-8",
    )
    report = prune_workspace_long_mem(tmp_path, dry_run=False)
    assert report.dry_run is False
    assert len(report.auto_removed) == 1
    assert len(report.prefs_removed) == 1
    assert report.auto_rewritten and report.prefs_rewritten
    assert report.conflicts == []

    mem = LongMemory()
    # 再造重复，经门面 prune
    mem.append_auto_rules(["规则乙"], tmp_path)
    # 手工塞入重复行（绕过 append 去重）模拟历史脏文件
    path = tmp_path / "agent.md"
    raw = path.read_text(encoding="utf-8")
    path.write_text(raw + "\n- [2099-01-01] 规则乙\n", encoding="utf-8")
    r2 = mem.prune(tmp_path)
    assert len(r2.auto_removed) == 1
    snap = mem.get(tmp_path)
    assert snap.agent_raw.count("规则乙") == 1


def test_append_uses_same_key_as_normalize():
    """写入路径与 prune 共用 normalize_mem_line_key。"""
    from app.context.long_mem import store as store_mod

    # 回归：模块内不再另定义 _rule_body_dedupe_key
    assert not hasattr(store_mod, "_rule_body_dedupe_key")
    assert normalize_mem_line_key(_format_auto_bullet("X")) == "x"


def test_detect_conflict_pytest_must_vs_forbid():
    """同一 pytest 主题：必须 vs 禁止 → 出 conflicts。"""
    lines = [
        "- [2026-12-14] 提交前必须跑 pytest",
        "- [2026-12-15] 禁止跑任何测试用例",
    ]
    conflicts = detect_line_conflicts(lines)
    assert len(conflicts) >= 1
    assert conflicts[0].reason.startswith("oppose_must_forbid:pytest")


def test_detect_conflict_empty_when_no_oppose():
    """仅正向规则 → conflicts 空。"""
    lines = [
        "- [2026-12-14] 提交前必须跑 pytest",
        "- [2026-12-15] 写 Python 优先用 pathlib",
    ]
    assert detect_line_conflicts(lines) == []


def test_prune_workspace_fills_conflicts(tmp_path: Path):
    """全量 prune 报告带上冲突；不因冲突删条。"""
    (tmp_path / "agent.md").write_text(
        render_agent_md(
            auto=(
                "- [2026-12-14] 提交前必须跑 pytest\n"
                "- [2026-12-15] 禁止跑 pytest\n"
            )
        ),
        encoding="utf-8",
    )
    report = prune_workspace_long_mem(tmp_path, dry_run=False)
    assert len(report.conflicts) >= 1
    raw = (tmp_path / "agent.md").read_text(encoding="utf-8")
    assert "必须跑 pytest" in raw
    assert "禁止跑 pytest" in raw


def test_prune_on_write_cleans_historical_auto_dupes(tmp_path: Path):
    """写入新规则时顺带压掉 Auto 历史重复（P2 轻量）。"""
    (tmp_path / "agent.md").write_text(
        render_agent_md(
            auto=(
                "- [2026-12-14] 旧重复\n"
                "- [2026-12-15] 旧重复\n"
            )
        ),
        encoding="utf-8",
    )
    mem = LongMemory()
    mem.append_auto_rules(
        ["全新规则"],
        tmp_path,
        settings=Settings(long_mem_prune_on_write=True),
    )
    raw = (tmp_path / "agent.md").read_text(encoding="utf-8")
    assert raw.count("旧重复") == 1
    assert "全新规则" in raw


def test_prune_on_write_can_disable(tmp_path: Path):
    """关闭开关时写入不清理历史重复。"""
    (tmp_path / "agent.md").write_text(
        render_agent_md(
            auto=(
                "- [2026-12-14] 旧重复\n"
                "- [2026-12-15] 旧重复\n"
            )
        ),
        encoding="utf-8",
    )
    mem = LongMemory()
    mem.append_auto_rules(
        ["另一条"],
        tmp_path,
        settings=Settings(long_mem_prune_on_write=False),
    )
    raw = (tmp_path / "agent.md").read_text(encoding="utf-8")
    assert raw.count("旧重复") == 2


def test_prune_on_write_prefs(tmp_path: Path):
    """写入偏好时顺带压 preferences 历史重复。"""
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n"
        "- [2026-12-14] 简洁中文\n"
        "- [2026-12-15] 简洁中文\n",
        encoding="utf-8",
    )
    mem = LongMemory()
    mem.append_preferences(
        ["喜欢表格"],
        tmp_path,
        settings=Settings(long_mem_prune_on_write=True),
    )
    text = (tmp_path / "preferences.md").read_text(encoding="utf-8")
    assert text.count("简洁中文") == 1
    assert "喜欢表格" in text


def test_detect_expired_lines_by_age():
    """超过 expire_days 的带日期行进过期列表；无日期与新行不进。"""
    lines = [
        "- [2026-01-01] 旧偏好",
        "- [2026-12-16] 新偏好",
        "- 无日期偏好",
    ]
    hits = detect_expired_lines(
        lines,
        source="preferences",
        expire_days=30,
        today=date(2026, 12, 17),
    )
    assert len(hits) == 1
    assert hits[0].dated == "2026-01-01"
    assert hits[0].age_days == 350
    assert hits[0].source == "preferences"


def test_detect_expired_disabled_when_days_zero():
    """expire_days=0 关闭过期扫描。"""
    hits = detect_expired_lines(
        ["- [2020-01-01] old"],
        source="auto",
        expire_days=0,
        today=date(2026, 12, 17),
    )
    assert hits == []


def test_prune_workspace_reports_expired_without_deleting(tmp_path: Path):
    """全量 prune 报告过期条，但不删文件里的过期行。"""
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n- [2026-01-01] 很旧的口味\n- [2026-12-16] 新口味\n",
        encoding="utf-8",
    )
    (tmp_path / "agent.md").write_text(
        render_agent_md(auto="- [2026-01-02] 旧规则仍保留"),
        encoding="utf-8",
    )
    before_prefs = (tmp_path / "preferences.md").read_text(encoding="utf-8")
    before_agent = (tmp_path / "agent.md").read_text(encoding="utf-8")
    report = prune_workspace_long_mem(
        tmp_path,
        settings=Settings(long_mem_expire_days=30, long_mem_p2b_audit_enabled=True),
        today=date(2026, 12, 17),
    )
    sources = {(x.source, x.dated) for x in report.expired}
    assert ("preferences", "2026-01-01") in sources
    assert ("auto", "2026-01-02") in sources
    assert (tmp_path / "preferences.md").read_text(encoding="utf-8") == before_prefs
    assert (tmp_path / "agent.md").read_text(encoding="utf-8") == before_agent


def test_detect_misbucket_ruleish_and_duplicate():
    """偏好含 pytest，或与 agent.md 同正文 → 误桶告警。"""
    prefs = [
        "- [2026-12-15] 提交代码前必须先跑 pytest",
        "- [2026-12-17] 用简洁的中文回复",
        "- [2026-12-17] 回答先给结论，再补一句依据",
    ]
    agent = ["- [2026-12-17] 回答先给结论，再补一句依据"]
    hints = detect_misbucket_prefs(prefs, agent)
    reasons = {h.reason for h in hints}
    assert any(r.startswith("ruleish_marker:") or r == "already_in_agent_md" for r in reasons)
    assert any("pytest" in h.line for h in hints)
    assert any(h.reason == "already_in_agent_md" for h in hints)
    assert all("简洁的中文" not in h.line for h in hints)


def test_prune_workspace_misbucket_does_not_move(tmp_path: Path):
    """误桶只进报告；preferences 与 agent.md 都不被自动搬迁。"""
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n- [2026-12-15] 写 Python 时优先用 pathlib，不要用 os.path\n"
        "- [2026-12-17] no emoji\n",
        encoding="utf-8",
    )
    (tmp_path / "agent.md").write_text(
        render_agent_md(auto="- [2026-12-15] 提交代码前必须先跑 pytest"),
        encoding="utf-8",
    )
    before_prefs = (tmp_path / "preferences.md").read_text(encoding="utf-8")
    before_agent = (tmp_path / "agent.md").read_text(encoding="utf-8")
    report = prune_workspace_long_mem(
        tmp_path,
        settings=Settings(long_mem_p2b_audit_enabled=True),
    )
    assert any("pathlib" in h.line for h in report.misbucket)
    assert (tmp_path / "preferences.md").read_text(encoding="utf-8") == before_prefs
    assert (tmp_path / "agent.md").read_text(encoding="utf-8") == before_agent


def test_p2b_audit_can_disable(tmp_path: Path):
    """关闭 P2b 开关时过期/误桶栏为空。"""
    (tmp_path / "preferences.md").write_text(
        "# Preferences\n\n- [2026-01-01] 提交前必须跑 pytest\n",
        encoding="utf-8",
    )
    report = prune_workspace_long_mem(
        tmp_path,
        settings=Settings(
            long_mem_p2b_audit_enabled=False,
            long_mem_expire_days=30,
        ),
        today=date(2026, 12, 17),
    )
    assert report.expired == []
    assert report.misbucket == []

