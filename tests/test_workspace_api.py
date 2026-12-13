"""FE-CHAT-B：工作区 HTTP 沙箱 API。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.tools.path_sandbox import get_workspace_root


def test_workspace_tree_root_and_escape() -> None:
    """列根目录成功；``../`` 出逃 403。"""
    client = TestClient(app)
    root = get_workspace_root()
    root.mkdir(parents=True, exist_ok=True)
    (root / "_fe_b_probe.txt").write_text("hi", encoding="utf-8")

    r = client.get("/workspace/tree", params={"path": "."})
    assert r.status_code == 200
    data = r.json()
    assert "entries" in data
    names = {e["name"] for e in data["entries"]}
    assert "_fe_b_probe.txt" in names

    bad = client.get("/workspace/tree", params={"path": "../"})
    assert bad.status_code == 403


def test_workspace_file_read_write_and_escape() -> None:
    """读写根内文件；出逃拒绝。"""
    client = TestClient(app)
    root = get_workspace_root()
    rel = "outputs/_fe_b_api.txt"
    target = root / "outputs"
    target.mkdir(parents=True, exist_ok=True)

    put = client.put(
        "/workspace/file",
        json={"path": rel, "content": "hello-fe-b\n"},
    )
    assert put.status_code == 200
    assert put.json().get("ok") is True

    get = client.get("/workspace/file", params={"path": rel})
    assert get.status_code == 200
    assert "hello-fe-b" in get.json()["content"]

    esc = client.get("/workspace/file", params={"path": "../README.md"})
    assert esc.status_code == 403

    put_esc = client.put(
        "/workspace/file",
        json={"path": "../outside.txt", "content": "nope"},
    )
    assert put_esc.status_code == 403


def test_workspace_shell_ok_escape_and_blacklist() -> None:
    """POST /workspace/shell：根内可跑；cwd 出逃与黑名单 403。"""
    client = TestClient(app)
    root = get_workspace_root()
    root.mkdir(parents=True, exist_ok=True)

    # Windows / Unix 均可用的短命令
    ok = client.post(
        "/workspace/shell",
        json={"command": "python -c \"print('b4b-shell-ok')\"", "working_directory": "."},
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["ok"] is True
    assert data["exit_code"] == 0
    assert data["timed_out"] is False
    assert "b4b-shell-ok" in (data.get("stdout") or "")
    assert data["cwd"] == "."
    assert "python" in data["command"]

    esc = client.post(
        "/workspace/shell",
        json={"command": "python -c \"print(1)\"", "working_directory": "../"},
    )
    assert esc.status_code == 403

    bad = client.post(
        "/workspace/shell",
        json={"command": "rm -rf /tmp/x", "working_directory": "."},
    )
    assert bad.status_code == 403
    assert "blacklist" in (bad.json().get("detail") or "").lower()
