"""FE-CHAT-A/B：对话壳 + IDE 壳静态资源。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import _STATIC_DIR, chat_page, index


def test_chat_shell_html_markers():
    """对话壳含侧栏、Composer、IDE、命令输出相关标记。"""
    html = index()
    assert "YuManus" in html
    assert 'id="sidebar"' in html
    assert 'id="sessionList"' in html
    assert 'id="timeline"' in html
    assert 'id="composer"' in html or 'id="input"' in html
    assert "composer-card" in html
    assert 'id="ide"' in html
    assert 'id="fileTree"' in html
    assert 'id="monacoHost"' in html
    assert 'id="termPanel"' in html
    assert 'id="termCmd"' in html
    assert 'id="btnTermRun"' in html
    assert 'id="btnSend"' in html
    assert 'id="btnStop"' in html
    assert "/static/chat/chat.css" in html
    assert "/static/chat/chat.js" in html
    assert "monaco-editor" in html
    assert chat_page() == html


def test_chat_js_wires_apis_and_ide():
    """chat.js 对接 stream/hitl/cancel/workspace，含思考折叠与 openWorkspacePath。"""
    js = (_STATIC_DIR / "chat" / "chat.js").read_text(encoding="utf-8")
    assert "/agent/stream" in js
    assert "/agent/hitl/resume" in js
    assert "/agent/cancel" in js
    assert "/workspace/tree" in js
    assert "/workspace/file" in js
    assert "/workspace/shell" in js
    assert "runWorkspaceShell" in js
    assert "appendHitl" in js
    assert "collapseThink" in js
    assert "openWorkspacePath" in js
    assert "monaco" in js.lower()
    assert "termLog" in js
    assert "EventSource" in js
    assert "yu_manus_chat_sessions" in js
    # FE-PENDING-THREAD：占位符不得当真实 thread_id 续聊
    assert "isRealThreadId" in js
    assert "THREAD_PLACEHOLDER" in js
    assert "scrubInvalidSessions" in js
    assert 'upsertSession(currentThread || "(pending)"' not in js


def test_chat_js_file_tree_icons():
    """FE-IDE-ICONS T0：文件树用 fileIcon 内联 SVG，不再写死 [D]/[F]。"""
    js = (_STATIC_DIR / "chat" / "chat.js").read_text(encoding="utf-8")
    assert "function fileIcon" in js
    assert "FILE_ICON_TYPES" in js
    assert '"[D]"' not in js
    assert '"[F]"' not in js
    css = (_STATIC_DIR / "chat" / "chat.css").read_text(encoding="utf-8")
    assert ".ico-dir" in css
    assert ".ico-py" in css


def test_chat_js_input_editable_while_running():
    """FE-IDE-ICONS T1：运行中输入框不锁（可打草稿），发送按钮仍禁用。"""
    js = (_STATIC_DIR / "chat" / "chat.js").read_text(encoding="utf-8")
    assert "el.input.disabled = on" not in js
    assert "el.btnSend.disabled = on" in js
    assert "INPUT_PLACEHOLDER_RUNNING" in js
    # 运行中先判 running 再清空输入，草稿不丢
    send_body = js.split("function sendMessage", 1)[1].split("function resumeHitl", 1)[0]
    assert send_body.index("running) return") < send_body.index('el.input.value = ""')


def test_chat_css_ide_layout():
    """浅色 DSH + IDE 栏样式。"""
    css = (_STATIC_DIR / "chat" / "chat.css").read_text(encoding="utf-8")
    assert "align-items: flex-end" in css
    assert "assistant-turn" in css
    assert ".think-line" in css
    assert "composer-card" in css
    assert "#ide" in css
    assert "file-tree" in css
    assert "term-panel" in css
    assert "term-run" in css
    assert "term-cmd" in css


def test_chat_static_files_served():
    """静态挂载与 workspace API 可达。"""
    from app.main import app

    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "fileTree" in r.text
    js = client.get("/static/chat/chat.js")
    assert js.status_code == 200
    assert "openWorkspacePath" in js.text
    tree = client.get("/workspace/tree", params={"path": "."})
    assert tree.status_code == 200


def test_static_dir_layout():
    """静态目录具备 chat / stream / legacy。"""
    assert (_STATIC_DIR / "chat" / "index.html").is_file()
    assert (_STATIC_DIR / "chat" / "chat.css").is_file()
    assert (_STATIC_DIR / "chat" / "chat.js").is_file()
    main_py = Path(__file__).resolve().parents[1] / "app" / "main.py"
    text = main_py.read_text(encoding="utf-8")
    assert "_STREAM_HTML" not in text
    assert "workspace_router" in text
