"""V6：任务级 verify_task 门禁。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import ToolMessage

from app.evaluation import verify_task
from app.plan import Plan


def test_disabled_always_passes():
    """门禁关闭直接通过。"""
    r = verify_task({"status": "completed"}, enabled=False)
    assert r.passed


def test_abandoned_skips_gate():
    """非成功终态放行总结。"""
    r = verify_task({"status": "abandoned", "plan_skipped": False, "plan": ["a"]})
    assert r.passed


def test_hard_progress_blocks_incomplete():
    """计划未完成则挡收工。"""
    plan = Plan.from_steps(["写", "测"])
    state = {**plan.to_state_updates(), "status": "completed"}
    r = verify_task(state, enabled=True, require_plan_done=True, require_tests=False)
    assert not r.passed
    assert "incomplete" in r.reason


def test_hard_progress_ok_when_done():
    """全部 done 通过硬进度。"""
    plan = Plan.from_steps(["写"])
    plan = plan.__class__.from_state(
        {
            **plan.to_state_updates(),
            "plan_step_index": 1,
            "plan_status": ["done"],
        }
    )
    state = {**plan.to_state_updates(), "status": "completed", "messages": []}
    r = verify_task(state, enabled=True, require_plan_done=True, require_tests=False)
    assert r.passed


def test_requires_test_evidence_when_plan_says_test():
    """步骤含「测」且无证据 → 失败；有 pytest exit0 → 通过。"""
    plan = Plan.from_steps(["改代码", "跑 pytest"])
    done = {
        **plan.to_state_updates(),
        "plan_step_index": 2,
        "plan_status": ["done", "done"],
        "status": "completed",
        "messages": [],
    }
    bad = verify_task(done, enabled=True, require_tests=None)
    assert not bad.passed

    good_state = {
        **done,
        "messages": [
            ToolMessage(
                content="exit_code=0\npytest ok",
                tool_call_id="1",
                name="run_shell",
            )
        ],
    }
    good = verify_task(good_state, enabled=True, require_tests=None)
    assert good.passed


def test_required_file_contains(tmp_path: Path):
    """关键文件须存在且可含文本。"""
    f = tmp_path / "out.txt"
    f.write_text("hello", encoding="utf-8")
    plan = Plan.empty_skipped()
    state = {
        **plan.to_state_updates(),
        "status": "completed",
        "plan_verify_files": [{"path": "out.txt", "text": "hello"}],
        "messages": [],
    }
    ok = verify_task(
        state,
        enabled=True,
        require_plan_done=True,
        require_tests=False,
        workspace_root=tmp_path,
    )
    assert ok.passed

    miss = verify_task(
        {
            **state,
            "plan_verify_files": [{"path": "out.txt", "text": "nope"}],
        },
        enabled=True,
        require_tests=False,
        workspace_root=tmp_path,
    )
    assert not miss.passed
