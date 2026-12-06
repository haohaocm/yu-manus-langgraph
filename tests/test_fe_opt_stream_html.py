"""FE-OPT：/stream 内嵌页含中文可观测卡片与 HITL 分区。"""

from __future__ import annotations

from app.main import stream_page


def test_stream_page_has_fe_opt_markers():
    """页面源码包含提问整理 / 是否规划 / HITL 分区与续聊提示相关片段。"""
    html = stream_page()
    assert "提问整理" in html
    assert "是否规划" in html
    assert "sessionBar" in html
    assert "hitlMcp" in html
    assert "renderRewriteCard" in html
    assert "renderClfCard" in html
    assert "续聊中" in html
    assert "新对话" in html


def test_stream_page_fe_stop_calls_cancel_then_close():
    """FE-STOP：停止须请求 /agent/cancel，再关闭本轮 SSE。"""
    html = stream_page()
    assert "/agent/cancel" in html
    assert "stop.onclick" in html
    assert "closeEs()" in html
    # 顺序：cancel 文案/路径出现在 closeEs 调用之前（粗检）
    i_cancel = html.find("/agent/cancel")
    i_stop_handler = html.find("stop.onclick")
    assert i_stop_handler > 0
    assert i_cancel > i_stop_handler
    assert "已取消" in html or "取消请求" in html


def test_stream_page_stores_and_sends_run_id():
    """RUN-ID：前端保存 start.run_id，Stop 时作为 query 传回。"""
    html = stream_page()
    assert "currentRunId" in html
    assert "q.set('run_id'" in html or 'q.set("run_id"' in html
    assert "data.run_id" in html
