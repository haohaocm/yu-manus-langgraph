"""S4-T1（RUN-RESUME）单测：第 5 条断线从第 6 条续传、三次刷新零重复工具调用、游标过期快照与图文统一订阅。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.multimodal.contracts import (
    get_attachment_registry,
    reset_attachment_registry_for_tests,
)
from app.runtime import run_stream_hub
from app.runtime.run_events import (
    RunEventStore,
    reset_run_event_store_for_tests,
)
from app.runtime.run_stream_hub import RunStreamHub, reset_run_stream_hub_for_tests


def _parse_sse(text: str) -> list[tuple[int | None, dict[str, Any]]]:
    """解析 SSE 文本为 ``(id, json_payload)`` 列表。"""
    out: list[tuple[int | None, dict[str, Any]]] = []
    cur_id: int | None = None
    for line in text.splitlines():
        if line.startswith("id:"):
            raw = line.split(":", 1)[1].strip()
            cur_id = int(raw) if raw.isdigit() else None
        elif line.startswith("data:"):
            payload = json.loads(line.split(":", 1)[1].strip())
            out.append((cur_id, payload))
            cur_id = None
    return out


def test_disconnect_at_5_resume_from_6_refresh_thrice_zero_duplicate_tools_and_cursor_expired(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    核心验收：
    1. 创建图文运行后仅执行 1 次工具调用；
    2. 订阅前 5 条后断线，凭 after_seq=5 与 Last-Event-ID: 5 均精准从第 6 条续传至终态；
    3. 刷新订阅三次工具调用计数始终为 1（零重复执行）；
    4. 历史裁剪导致游标过期时，返回 cursor_expired 状态快照与明确提示。
    """
    db_file = tmp_path / "resume_events.sqlite"
    monkeypatch.setenv("RUNTIME_EVENTS_SQLITE_PATH", str(db_file))
    monkeypatch.setenv("INGRESS_API_KEY", "")
    get_settings.cache_clear()
    reset_run_event_store_for_tests()
    reset_run_stream_hub_for_tests()
    reset_attachment_registry_for_tests()

    tool_invocations = {"count": 0}

    def _fake_producer(message, **kwargs):
        tool_invocations["count"] += 1
        tid = kwargs.get("thread_id", "t_resume")
        rid = kwargs.get("run_id", "")
        att_ids = list(kwargs.get("attachment_ids") or [])
        yield {"type": "start", "thread_id": tid, "run_id": rid, "attachment_ids": att_ids}
        for i in range(1, 8):
            yield {
                "type": "tool" if i == 3 else "node",
                "node": f"n{i}",
                "step_id": f"s{i}",
                "duration_ms": 10.0,
                "cost_cny": 0.001,
                "price_source": "test_table",
                "summary": f"event_{i}",
            }
        yield {
            "type": "done",
            "status": "completed",
            "answer": "已依据截图修复完成",
            "verification_state": "verified",
            "thread_id": tid,
            "run_id": rid,
        }

    store = RunEventStore(db_path=db_file)
    hub = RunStreamHub(store=store, event_producer=_fake_producer)
    monkeypatch.setattr(run_stream_hub, "_DEFAULT_HUB", hub)

    try:
        # 登记一个合法图片附件验证图文请求统一接入
        att = get_attachment_registry().register_draft(
            owner_id="alice",
            filename="err.png",
            mime_type="image/png",
            size_bytes=64,
            width=10,
            height=10,
            sha256="a" * 64,
            storage_key="err.png",
        )

        client = TestClient(app)
        # 首次创建 + 两次重复幂等创建（模拟客户端重试/刷新）
        body = {
            "message": "",
            "attachment_ids": [att.id],
            "owner_id": "alice",
            "idempotency_key": "idem-resume-01",
        }
        c1 = client.post("/agent/runs", json=body)
        assert c1.status_code == 200 and c1.json()["created"] is True
        rid = c1.json()["run_id"]
        assert c1.json()["attachment_ids"] == [att.id]

        c2 = client.post("/agent/runs", json=body)
        assert c2.status_code == 200 and c2.json()["created"] is False and c2.json()["run_id"] == rid

        assert hub.wait_run_finished(rid, timeout_sec=10.0) is True
        assert tool_invocations["count"] == 1

        # 第一次订阅：只收前 5 条模拟第 5 条断线
        r_part1 = client.get(f"/agent/runs/{rid}/events?after_seq=0&max_events=5")
        assert r_part1.status_code == 200
        ev_part1 = _parse_sse(r_part1.text)
        assert [s for s, _ in ev_part1] == [1, 2, 3, 4, 5]

        # 断线续传：用 after_seq=5 从第 6 条续传到终态第 9 条
        r_part2 = client.get(f"/agent/runs/{rid}/events?after_seq=5")
        assert r_part2.status_code == 200
        ev_part2 = _parse_sse(r_part2.text)
        assert [s for s, _ in ev_part2] == [6, 7, 8, 9]
        assert ev_part2[-1][1]["type"] == "done"

        # 再用标准 Last-Event-ID 头刷新两次，共刷新三次，工具调用次数仍严格为 1
        for _ in range(2):
            r_hdr = client.get(f"/agent/runs/{rid}/events", headers={"Last-Event-ID": "5"})
            assert r_hdr.status_code == 200
            ev_hdr = _parse_sse(r_hdr.text)
            assert [s for s, _ in ev_hdr] == [6, 7, 8, 9]
        assert tool_invocations["count"] == 1

        # 游标过期场景：裁剪前 6 条（保留 7..9），客户端仍请求 after_seq=2
        pruned = store.prune_events_before(rid, min_keep_seq=7)
        assert pruned == 6

        r_exp = client.get(f"/agent/runs/{rid}/events?after_seq=2")
        assert r_exp.status_code == 200
        ev_exp = _parse_sse(r_exp.text)
        assert ev_exp[0][1]["type"] == "cursor_expired"
        assert ev_exp[0][1]["min_retained_seq"] == 7
        assert ev_exp[0][1]["status"] == "completed"
        assert "快照" in ev_exp[0][1]["hint"]
        assert [s for s, _ in ev_exp[1:]] == [7, 8, 9]
    finally:
        store.close()
        reset_run_stream_hub_for_tests()
        reset_run_event_store_for_tests()
        reset_attachment_registry_for_tests()
        get_settings.cache_clear()
