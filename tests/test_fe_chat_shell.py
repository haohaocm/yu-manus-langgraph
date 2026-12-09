"""FE-CHAT-A / FE-DSH-UI：对话壳入口与静态资源。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import _STATIC_DIR, chat_page, index


def test_chat_shell_html_markers():
    """对话壳含侧栏、Composer、HITL/Stop、开发者抽屉相关标记。"""
    html = index()
    assert "YuManus" in html
    assert 'id="sidebar"' in html
    assert 'id="sessionList"' in html
    assert 'id="timeline"' in html
    assert 'id="composer"' in html or 'id="input"' in html
    assert "composer-card" in html
    assert 'id="btnSend"' in html
    assert 'id="btnStop"' in html
    assert 'id="btnNew"' in html
    assert 'id="devToggle"' in html
    assert "/static/chat/chat.css" in html
    assert "/static/chat/chat.js" in html
    assert chat_page() == html


def test_chat_js_wires_apis_and_ux():
    """chat.js 对接 stream/hitl/cancel，并含 DSH 思考折叠与 HITL。"""
    js = (_STATIC_DIR / "chat" / "chat.js").read_text(encoding="utf-8")
    assert "/agent/stream" in js
    assert "/agent/hitl/resume" in js
    assert "/agent/cancel" in js
    assert "appendHitl" in js
    assert "collapseThink" in js
    assert "appendThinkLine" in js
    assert "assistant-turn" in js
    assert "EventSource" in js
    assert "Shift+Enter" in js or "shiftKey" in js
    assert "yu_manus_chat_sessions" in js
    assert "btnNew" in js or "newChat" in js


def test_chat_css_dsh_layout_markers():
    """浅色 DSH：用户右对齐、思考小字、Composer 卡。"""
    css = (_STATIC_DIR / "chat" / "chat.css").read_text(encoding="utf-8")
    assert "align-items: flex-end" in css
    assert "assistant-turn" in css
    assert ".think-line" in css
    assert "composer-card" in css
    assert "--user-bg" in css


def test_chat_static_files_served():
    """静态挂载可取到 css/js。"""
    from app.main import app

    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "timeline" in r.text
    css = client.get("/static/chat/chat.css")
    assert css.status_code == 200
    assert "--bg" in css.text
    js = client.get("/static/chat/chat.js")
    assert js.status_code == 200
    assert "startStream" in js.text
    assert "collapseThink" in js.text
    stream = client.get("/stream")
    assert stream.status_code == 200
    assert "sessionBar" in stream.text
    legacy = client.get("/legacy-run")
    assert legacy.status_code == 200


def test_static_dir_layout():
    """静态目录具备 chat / stream / legacy。"""
    assert (_STATIC_DIR / "chat" / "index.html").is_file()
    assert (_STATIC_DIR / "chat" / "chat.css").is_file()
    assert (_STATIC_DIR / "chat" / "chat.js").is_file()
    assert (_STATIC_DIR / "stream" / "index.html").is_file()
    assert (_STATIC_DIR / "legacy_run.html").is_file()
    main_py = Path(__file__).resolve().parents[1] / "app" / "main.py"
    text = main_py.read_text(encoding="utf-8")
    assert "_STREAM_HTML" not in text
    assert "_INDEX_HTML" not in text
