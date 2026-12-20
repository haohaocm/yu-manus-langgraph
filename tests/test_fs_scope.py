"""FS-SCOPE T0：只读路径解析 + 敏感黑名单（不挂工具、不调 LLM）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.hitl.policy import HitlDecision, classify_tool_call
from app.tools.fs_tools import grep_text, list_dir_entries, read_file_text
from app.tools.fs_write import write_text_safe
from app.tools.path_sandbox import (
    PathSandboxError,
    read_path_deny_reason,
    resolve_read_safe,
    resolve_safe,
)


def test_resolve_read_safe_allows_inside_workspace(tmp_path: Path):
    """工作根内普通文件仍可解析。"""
    target = tmp_path / "notes.md"
    target.write_text("ok", encoding="utf-8")
    s = Settings(workspace_root=str(tmp_path), fs_scope_read_enabled=True)
    got = resolve_read_safe("notes.md", root=tmp_path, settings=s)
    assert got == target.resolve()


def test_resolve_read_safe_allows_outside_nonsensitive(tmp_path: Path):
    """开关打开时，根外非敏感绝对路径可解析。"""
    outside_dir = tmp_path / "outside_ok"
    outside_dir.mkdir()
    outside = outside_dir / "readme.txt"
    outside.write_text("hello", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    s = Settings(workspace_root=str(workspace), fs_scope_read_enabled=True)
    got = resolve_read_safe(str(outside), root=workspace, settings=s)
    assert got == outside.resolve()
    assert got.read_text(encoding="utf-8") == "hello"


def test_resolve_read_safe_denies_ssh_dir(tmp_path: Path):
    """路径段落在 .ssh 下则拒绝，即使文件本身不叫密钥名。"""
    ssh = tmp_path / "home" / ".ssh"
    ssh.mkdir(parents=True)
    secret = ssh / "config"
    secret.write_text("Host x", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    s = Settings(workspace_root=str(workspace), fs_scope_read_enabled=True)
    with pytest.raises(PathSandboxError, match="sensitive"):
        resolve_read_safe(str(secret), root=workspace, settings=s)


def test_resolve_read_safe_denies_dotdot_into_ssh(tmp_path: Path):
    """先 resolve 再匹配，``..`` 绕进 .ssh 仍拒绝。"""
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "id_rsa").write_text("k", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sneaky = str(workspace / ".." / ".ssh" / "id_rsa")
    s = Settings(workspace_root=str(workspace), fs_scope_read_enabled=True)
    with pytest.raises(PathSandboxError, match="sensitive"):
        resolve_read_safe(sneaky, root=workspace, settings=s)


def test_resolve_read_safe_denies_env_but_allows_example(tmp_path: Path):
    """名为 .env 拒绝；.env.example 放行。"""
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    env.write_text("SECRET=1", encoding="utf-8")
    example.write_text("SECRET=", encoding="utf-8")
    s = Settings(workspace_root=str(tmp_path), fs_scope_read_enabled=True)
    with pytest.raises(PathSandboxError, match="sensitive"):
        resolve_read_safe(".env", root=tmp_path, settings=s)
    got = resolve_read_safe(".env.example", root=tmp_path, settings=s)
    assert got == example.resolve()


def test_resolve_read_safe_denies_pem_suffix(tmp_path: Path):
    """*.pem 拒绝。"""
    pem = tmp_path / "cert.pem"
    pem.write_text("-----BEGIN", encoding="utf-8")
    s = Settings(workspace_root=str(tmp_path), fs_scope_read_enabled=True)
    with pytest.raises(PathSandboxError, match="sensitive"):
        resolve_read_safe("cert.pem", root=tmp_path, settings=s)


def test_resolve_read_safe_disabled_keeps_workspace_lock(tmp_path: Path):
    """关闭开关后，根外路径回到旧沙箱拒绝。"""
    outside = tmp_path.parent / f"fs_scope_outside_{tmp_path.name}.txt"
    outside.write_text("x", encoding="utf-8")
    s = Settings(workspace_root=str(tmp_path), fs_scope_read_enabled=False)
    with pytest.raises(PathSandboxError, match="escapes"):
        resolve_read_safe(str(outside), root=tmp_path, settings=s)
    # 写路径沙箱本来就不放出根
    with pytest.raises(PathSandboxError, match="escapes"):
        resolve_safe(str(outside), root=tmp_path, settings=s)


def test_read_path_deny_reason_windows_prefix():
    """Windows 系统前缀命中（用假绝对路径字符串，不要求本机真有该目录）。"""
    fake = Path(r"C:\Windows\System32\drivers\etc\hosts")
    reason = read_path_deny_reason(fake, settings=Settings())
    assert reason is not None
    assert "prefix" in reason or "windows" in reason.lower()


def test_resolve_read_safe_rejects_empty_and_nul(tmp_path: Path):
    s = Settings(workspace_root=str(tmp_path), fs_scope_read_enabled=True)
    with pytest.raises(PathSandboxError, match="empty"):
        resolve_read_safe("  ", root=tmp_path, settings=s)
    with pytest.raises(PathSandboxError, match="NUL"):
        resolve_read_safe("a\x00b", root=tmp_path, settings=s)


def test_read_tools_can_read_outside_nonsensitive(tmp_path: Path):
    """T1：根外普通文件，三个只读入口都能用。"""
    outside = tmp_path / "out"
    outside.mkdir()
    target = outside / "hello.txt"
    target.write_text("alpha\nneedle\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    s = Settings(workspace_root=str(ws), fs_scope_read_enabled=True)
    listing = list_dir_entries(str(outside), root=ws, settings=s)
    assert "error:" not in listing
    assert "hello.txt" in listing
    content = read_file_text(str(target), root=ws, settings=s)
    assert "needle" in content
    hits = grep_text("needle", str(outside), root=ws, settings=s)
    assert "error:" not in hits
    assert "needle" in hits


def test_read_tools_deny_sensitive_and_write_still_locked(tmp_path: Path):
    """T1：敏感路径 error；同一根外普通路径写盘仍失败。"""
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    secret = ssh / "config"
    secret.write_text("Host x\n", encoding="utf-8")
    outside = tmp_path / "plain.txt"
    outside.write_text("ok", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    s = Settings(workspace_root=str(ws), fs_scope_read_enabled=True)
    denied = read_file_text(str(secret), root=ws, settings=s)
    assert denied.startswith("error:")
    assert "sensitive" in denied or "denied" in denied
    grep_out = grep_text("Host", str(tmp_path), glob="*", root=ws, settings=s)
    assert "Host x" not in grep_out
    wrote = write_text_safe(str(outside), "nope", root=ws, settings=s)
    assert str(wrote).startswith("error:") or "escape" in str(wrote).lower() or "workspace" in str(wrote).lower()


def test_hitl_scheme_a_outside_auto_sensitive_deny(tmp_path: Path):
    """T2 方案 A：根外普通读自动；敏感路径硬拒，不弹批准。"""
    outside = tmp_path / "plain.txt"
    outside.write_text("ok", encoding="utf-8")
    ssh = tmp_path / ".ssh" / "id_rsa"
    ssh.parent.mkdir()
    ssh.write_text("k", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    auto = classify_tool_call(
        "read_file",
        {"path": str(outside)},
        workspace_root=ws,
    )
    assert auto.decision == HitlDecision.ALLOW_AUTO
    denied = classify_tool_call(
        "read_file",
        {"path": str(ssh)},
        workspace_root=ws,
    )
    assert denied.decision == HitlDecision.HARD_DENY
    assert denied.decision != HitlDecision.NEED_APPROVE
