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
