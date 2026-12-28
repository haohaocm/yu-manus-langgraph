"""S4-T4（TRACE-VIEW）与 S4-T5（TRACE-REPLAY）单测：失败行定位、METRICS 对账、脱敏导出与禁网禁写回放分歧定位。"""

from __future__ import annotations

import json
import socket
from pathlib import Path

from app.runtime.run_events import RunEventStore
from app.runtime.trace_replay import (
    load_replay_fixture,
    replay_trace_offline,
    save_replay_fixture,
    trace_to_fixture,
)
from app.runtime.trace_view import build_trace_view, export_redacted_trace


def _seed_trace_with_edit_failure_and_recovery(store: RunEventStore, run_id: str) -> None:
    """构造一条包含编辑失败、定位失败行、重试成功与敏感数据的完整轨迹。"""
    store.ensure_run(run_id, thread_id="t_trace")
    store.append_event(
        run_id,
        "model",
        step_id="step_1",
        model_tier="local",
        model_name="Qwen2.5-32B-AWQ",
        duration_ms=120.0,
        cost_cny=0.0,
        price_source="local_free",
        tokens_in=400,
        tokens_out=120,
        payload={
            "retrieved_files": ["app/calc.py", "tests/test_calc.py"],
            "context_decisions": ["keep:app/calc.py", "trim:old_log"],
            "model_response": "try str_replace on app/calc.py",
            "data_uri": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==",
            "private_body": "CONFIDENTIAL_CUSTOMER_RECORD_XYZ",
        },
    )
    store.append_event(
        run_id,
        "tool",
        step_id="step_1",
        duration_ms=15.0,
        cost_cny=0.0,
        price_source="none",
        payload={
            "tool_name": "str_replace",
            "args_summary": "path=app/calc.py token=sk-live-abcdef1234567890abcdef",
            "ok": False,
            "mismatch_line": 42,
            "retry_reason": "str_replace mismatch at line 42: missing docstring line",
            "tool_result": "error: mismatch at line 42",
        },
    )
    store.append_event(
        run_id,
        "model",
        step_id="step_2",
        model_tier="deepseek",
        model_name="deepseek-chat",
        duration_ms=310.0,
        cost_cny=0.012,
        price_source="deepseek_table",
        tokens_in=600,
        tokens_out=180,
        payload={
            "retrieved_files": ["app/calc.py"],
            "model_response": "re-read line 42 and apply fixed str_replace",
            "retry_reason": "recovered after reading exact line 42",
        },
    )
    store.append_event(
        run_id,
        "verification",
        step_id="step_2",
        duration_ms=450.0,
        cost_cny=0.0,
        price_source="none",
        payload={
            "tool_name": "run_shell",
            "args_summary": "pytest tests/test_calc.py -q",
            "tool_result": "2 passed",
            "verification_state": "verified",
        },
    )
    store.append_event(
        run_id,
        "done",
        step_id="step_2",
        duration_ms=5.0,
        payload={"status": "completed", "verification_state": "verified"},
    )


def test_trace_view_locates_edit_failure_reconciles_metrics_and_exports_redacted(
    tmp_path: Path,
) -> None:
    """能定位编辑失败行 42、重试原因与最终检查；与 METRICS 对账一致；导出无原图/密钥/私有正文。"""
    store = RunEventStore(db_path=tmp_path / "trace.sqlite")
    try:
        _seed_trace_with_edit_failure_and_recovery(store, "run_edit_ok")
        view = build_trace_view(store, "run_edit_ok")
        assert view.metrics_reconciled is True
        assert view.status == "completed"
        assert view.verification_state == "verified"
        assert len(view.steps) == 2

        s1, s2 = view.steps[0], view.steps[1]
        assert s1.model_tier == "local"
        assert s1.edit_failure_line == 42
        assert "line 42" in s1.retry_reason
        assert "app/calc.py" in s1.retrieved_files
        assert s2.model_tier == "deepseek"
        assert s2.verification_state == "verified"

        # 对账：总耗时与总费用精确匹配 summarize_run_metrics
        metrics = store.summarize_run_metrics("run_edit_ok")
        assert view.total_duration_ms == metrics.total_duration_ms == 900.0
        assert view.total_cost_cny == metrics.total_cost_cny == 0.012
        assert view.total_tokens_in == 1000 and view.total_tokens_out == 300

        # 导出脱敏校验：零原图 Base64、零密钥、零私有正文
        exported = export_redacted_trace(store, "run_edit_ok")
        dumped = json.dumps(exported, ensure_ascii=False)
        assert "iVBORw0KGgoAAAANSUhEUg" not in dumped
        assert "sk-live-abcdef1234567890" not in dumped
        assert "CONFIDENTIAL_CUSTOMER_RECORD_XYZ" not in dumped
    finally:
        store.close()


def test_offline_replay_success_failure_no_net_no_write_and_first_divergence(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    禁网、禁写原仓回放成功与失败轨迹各一条：
    1. 终态与验证状态 100% 一致，零网络、零文件写入；
    2. 故意修改第 2 步输入后，立即定位第一处分歧在 step_2（index=1）。
    """
    # 禁网守卫：若回放期间触发任何 socket 连接则立即报错
    def _forbid_network(*args, **kwargs):
        raise AssertionError("network access forbidden during offline replay")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    # 准备原仓哨兵文件确认零写入
    repo_dir = tmp_path / "untouched_repo"
    repo_dir.mkdir()
    sentinel = repo_dir / "keep.py"
    sentinel.write_text("KEEP = True\n", encoding="utf-8", newline="\n")
    before_bytes = sentinel.read_bytes()

    store = RunEventStore(db_path=tmp_path / "replay.sqlite")
    try:
        # 轨迹 1：成功轨迹
        _seed_trace_with_edit_failure_and_recovery(store, "run_pass")
        exp_pass = export_redacted_trace(store, "run_pass")
        fix_pass = trace_to_fixture(exp_pass)
        fix_path = save_replay_fixture(fix_pass, tmp_path / "fixtures" / "pass.json")
        loaded_pass = load_replay_fixture(fix_path)

        out_pass = replay_trace_offline(loaded_pass)
        assert out_pass.ok is True
        assert out_pass.diverged is False
        assert out_pass.final_status == "completed"
        assert out_pass.final_verification_state == "verified"
        assert out_pass.replayed_steps == 2
        assert out_pass.network_calls_count == 0
        assert out_pass.side_effects_count == 0

        # 轨迹 2：失败轨迹（验证失败）
        store.ensure_run("run_fail", thread_id="t_fail")
        store.append_event(
            "run_fail",
            "model",
            step_id="f1",
            model_tier="local",
            payload={"model_response": "attempt fix", "verification_state": "failed"},
        )
        store.append_event(
            "run_fail",
            "done",
            step_id="f1",
            payload={"status": "budget_exceeded", "verification_state": "failed"},
        )
        fix_fail = trace_to_fixture(export_redacted_trace(store, "run_fail"))
        out_fail = replay_trace_offline(fix_fail)
        assert out_fail.ok is True
        assert out_fail.final_status == "budget_exceeded"
        assert out_fail.final_verification_state == "failed"

        # 故意更改 step_2 的输入 → 必须立即停在第一处分歧 step_2（index=1）
        div = replay_trace_offline(
            loaded_pass,
            override_step_inputs={"step_2": {"mutated": "changed_input_payload"}},
        )
        assert div.ok is False
        assert div.diverged is True
        assert div.first_divergence_step == "step_2"
        assert div.first_divergence_index == 1
        assert div.expected_digest != div.actual_digest
        assert div.replayed_steps == 1  # step_1 正常回放，到 step_2 立即停止

        # 原仓文件零修改
        assert sentinel.read_bytes() == before_bytes
    finally:
        store.close()
