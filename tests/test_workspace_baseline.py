"""S3-T0（WS-BASE）单测：Git 与非 Git 工作区基线采集、忽略/敏感隔离与原仓零污染。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.workspaces.baseline import (
    BaselineError,
    BaselineMode,
    capture_workspace_baseline,
    load_baseline_manifest,
    save_baseline_manifest,
    sha256_bytes,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


def _init_sample_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "Tester")

    (repo / ".gitignore").write_text("*.log\nignored_dir/\n", encoding="utf-8", newline="\n")
    (repo / "committed.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    (repo / "staged_file.py").write_text("STAGED = 'old'\n", encoding="utf-8", newline="\n")
    (repo / "unstaged_file.py").write_text("UNSTAGED = 'old'\n", encoding="utf-8", newline="\n")
    _git(repo, "add", ".gitignore", "committed.py", "staged_file.py", "unstaged_file.py")
    _git(repo, "commit", "-m", "initial commit")

    # 1) 已暂存修改 + 新增已暂存文件
    (repo / "staged_file.py").write_text("STAGED = 'staged_v2'\n", encoding="utf-8", newline="\n")
    (repo / "staged_new.py").write_text("NEW_STAGED = True\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "staged_file.py", "staged_new.py")

    # 2) 未暂存修改
    (repo / "unstaged_file.py").write_text("UNSTAGED = 'dirty_v2'\n", encoding="utf-8", newline="\n")

    # 3) 授权未跟踪文件
    (repo / "untracked_ok.py").write_text("EXTRA = 42\n", encoding="utf-8", newline="\n")

    # 4) 忽略文件与敏感文件（均不得进入基线）
    (repo / "debug.log").write_text("ignore me\n", encoding="utf-8")
    (repo / "ignored_dir").mkdir()
    (repo / "ignored_dir" / "cache.txt").write_text("skip\n", encoding="utf-8")
    (repo / ".env").write_text("OPENAI_API_KEY=sk-secret-123456\n", encoding="utf-8")


def test_git_baseline_working_snapshot_and_committed_only_preserve_status(
    tmp_path: Path,
) -> None:
    """构造已暂存、未暂存、未跟踪、忽略与敏感文件，核对两模式基线准确且原仓 git status 不变。"""
    repo = tmp_path / "repo"
    _init_sample_git_repo(repo)
    status_before = _git(repo, "status", "--porcelain=v1", "--ignored")

    snap_work = tmp_path / "snap_work"
    b_work = capture_workspace_baseline(
        repo,
        mode=BaselineMode.WORKING_SNAPSHOT,
        snapshot_dir=snap_work,
    )
    assert b_work.is_git_repo is True
    assert b_work.head_commit and len(b_work.head_commit) >= 7
    assert "staged_file.py" in b_work.staged_files
    assert "staged_new.py" in b_work.staged_files
    assert "unstaged_file.py" in b_work.unstaged_files
    assert "untracked_ok.py" in b_work.untracked_files
    # 忽略与敏感文件不进基线
    assert "debug.log" not in b_work.files
    assert "ignored_dir/cache.txt" not in b_work.files
    assert ".env" not in b_work.files
    assert ".env" in b_work.blocked_sensitive_files
    assert any("debug.log" in p for p in b_work.ignored_files)
    # 快照文件内容与摘要精准一致
    assert b_work.files["staged_file.py"].sha256 == sha256_bytes(b"STAGED = 'staged_v2'\n")
    assert b_work.files["unstaged_file.py"].sha256 == sha256_bytes(b"UNSTAGED = 'dirty_v2'\n")
    assert b_work.files["untracked_ok.py"].sha256 == sha256_bytes(b"EXTRA = 42\n")
    assert (snap_work / "untracked_ok.py").read_text(encoding="utf-8") == "EXTRA = 42\n"
    assert not (snap_work / ".env").exists()
    assert not (snap_work / "debug.log").exists()

    # 仅已提交版本模式：仅包含 HEAD 内容，不含未提交新增或脏改
    snap_commit = tmp_path / "snap_commit"
    b_commit = capture_workspace_baseline(
        repo,
        mode=BaselineMode.COMMITTED_ONLY,
        snapshot_dir=snap_commit,
    )
    assert b_commit.files["staged_file.py"].sha256 == sha256_bytes(b"STAGED = 'old'\n")
    assert b_commit.files["unstaged_file.py"].sha256 == sha256_bytes(b"UNSTAGED = 'old'\n")
    assert "staged_new.py" not in b_commit.files
    assert "untracked_ok.py" not in b_commit.files
    assert (snap_commit / "unstaged_file.py").read_text(encoding="utf-8") == "UNSTAGED = 'old'\n"

    # 持久化与反序列化往返一致
    manifest_path = tmp_path / "baseline.json"
    save_baseline_manifest(b_work, manifest_path)
    loaded = load_baseline_manifest(manifest_path)
    assert loaded.to_dict() == b_work.to_dict()

    # 关键验收：原仓 git status 丝毫未变
    status_after = _git(repo, "status", "--porcelain=v1", "--ignored")
    assert status_after == status_before


def test_non_git_project_uses_directory_snapshot_and_rejects_committed_only(
    tmp_path: Path,
) -> None:
    """非 Git 项目走目录副本快照并排除敏感/缓存文件；请求 committed_only 明确报错。"""
    proj = tmp_path / "plain_project"
    proj.mkdir()
    (proj / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (proj / ".env").write_text("SECRET=123\n", encoding="utf-8")
    (proj / "__pycache__").mkdir()
    (proj / "__pycache__" / "app.cpython-311.pyc").write_bytes(b"\x00\x01\x02")

    with pytest.raises(BaselineError):
        capture_workspace_baseline(proj, mode=BaselineMode.COMMITTED_ONLY)

    snap = tmp_path / "plain_snap"
    b = capture_workspace_baseline(proj, mode=BaselineMode.WORKING_SNAPSHOT, snapshot_dir=snap)
    assert b.is_git_repo is False
    assert b.head_commit is None
    assert list(b.files.keys()) == ["app.py"]
    assert ".env" in b.blocked_sensitive_files
    assert (snap / "app.py").read_text(encoding="utf-8") == "print('hi')\n"
    assert not (snap / ".env").exists()
