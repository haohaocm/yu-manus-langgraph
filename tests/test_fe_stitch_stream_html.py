"""FE-STITCH：/stream 组句、Enter/Shift+Enter、500ms 防抖。"""

from __future__ import annotations

from app.main import stream_page


def test_stream_page_fe_stitch_markers():
    """源码含防抖常量、缓冲、Enter 提交与 Shift 换行。"""
    html = stream_page()
    assert "STITCH_MS = 500" in html
    assert "pendingParts" in html
    assert "commitStitchIntent" in html
    assert "clearStitchBuffer" in html
    assert "flushStitchSend" in html
    assert "Shift+Enter" in html or "shiftKey" in html
    assert "ev.key !== 'Enter'" in html or 'ev.key !== "Enter"' in html
    assert "setTimeout(flushStitchSend, STITCH_MS)" in html
    # Stop / 新对话清缓冲
    assert "clearStitchBuffer('用户停止')" in html
    assert "clearStitchBuffer('新对话')" in html
