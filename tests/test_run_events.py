"""S4-T0（RUN-EVENT）单测：并发递增序号、唯一终态、先写库再推送、脱敏与删正文汇总。"""

from __future__ import annotations

import threading
from pathlib import Path

from app.runtime.run_events import RunEventStore


def test_concurrent_runs_monotonic_seq_single_terminal_and_write_before_push(
    tmp_path: Path,
) -> None:
    """并发写入多条事件与多条终态：序号唯一递增、仅保留一条终态、回调触发时事件已在库中。"""
    store = RunEventStore(db_path=tmp_path / "events.sqlite")
    try:
        pushed_verified_in_db: list[tuple[str, int]] = []
        lock = threading.Lock()

        def _on_push(ev) -> None:
            # 校验“先写库再推送”：回调时立即从 SQLite 可读到该 seq
            rows = store.list_events(ev.run_id, after_seq=ev.seq - 1, limit=1)
            assert len(rows) == 1 and rows[0].seq == ev.seq
            with lock:
                pushed_verified_in_db.append((ev.run_id, ev.seq))

        def _worker(rid: str, count: int) -> None:
            for i in range(count):
                store.append_event(
                    rid,
                    "tool" if i % 2 else "model",
                    step_id=f"step_{i}",
                    duration_ms=12.5,
                    cost_cny=0.002 if i % 2 == 0 else 0.0,
                    price_source="pricing_table" if i % 2 == 0 else "none",
                    tokens_in=100,
                    tokens_out=50,
                    payload={"note": f"secret sk-proj-1234567890abcdef1234567890 idx={i}"},
                    on_persisted=_on_push,
                )
            # 故意并发/重复触发两次终态，应只有第一条落盘
            e1 = store.append_event(rid, "done", step_id="end", payload={"status": "completed"})
            e2 = store.append_event(rid, "error", step_id="end2", payload={"error": "late"})
            assert e1 is not None and e1.is_terminal is True
            assert e2 is None

        threads = [
            threading.Thread(target=_worker, args=(f"run_{k}", 10))
            for k in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        for k in range(4):
            rid = f"run_{k}"
            evs = store.list_events(rid)
            seqs = [e.seq for e in evs]
            assert seqs == list(range(1, 12))  # 10 条过程事件 + 1 条唯一终态
            terminals = [e for e in evs if e.is_terminal]
            assert len(terminals) == 1
            assert terminals[0].event_type == "done"
            # 敏感令牌已在落盘前脱敏
            for e in evs:
                assert "sk-proj-1234567890" not in str(e.payload)
                assert "sk-proj-1234567890" not in e.summary_redacted

        assert len(pushed_verified_in_db) == 40
    finally:
        store.close()


def test_strip_bodies_preserves_cost_and_duration_summary(tmp_path: Path) -> None:
    """删去全部事件正文后，仍可从标量列准确汇总总成本、按价格来源分布与总耗时。"""
    store = RunEventStore(db_path=tmp_path / "metrics.sqlite")
    try:
        rid = "run_cost_check"
        store.append_event(
            rid,
            "model",
            step_id="s1",
            duration_ms=250.0,
            cost_cny=0.015,
            price_source="deepseek_table",
            tokens_in=500,
            tokens_out=200,
            summary="包含私有正文",
            payload={"prompt": "sensitive body"},
        )
        store.append_event(
            rid,
            "tool",
            step_id="s1",
            duration_ms=80.5,
            cost_cny=0.0,
            price_source="local_free",
            payload={"stdout": "long output"},
        )
        store.append_event(
            rid,
            "verification",
            step_id="s2",
            duration_ms=420.0,
            cost_cny=0.005,
            price_source="cloud_table",
            tokens_in=300,
            tokens_out=100,
            payload={"verification_state": "verified"},
        )
        store.append_event(rid, "done", step_id="s2", duration_ms=5.0, payload={"status": "completed"})

        before = store.summarize_run_metrics(rid)
        stripped = store.strip_event_bodies(rid)
        assert stripped == 4

        evs = store.list_events(rid)
        assert all(e.payload is None and e.summary_redacted == "" for e in evs)

        after = store.summarize_run_metrics(rid)
        assert after.total_cost_cny == before.total_cost_cny == 0.02
        assert after.total_duration_ms == before.total_duration_ms == 755.5
        assert after.total_tokens_in == 800
        assert after.total_tokens_out == 300
        assert after.cost_by_price_source["deepseek_table"] == 0.015
        assert after.cost_by_price_source["cloud_table"] == 0.005
        assert after.terminal_count == 1
    finally:
        store.close()
