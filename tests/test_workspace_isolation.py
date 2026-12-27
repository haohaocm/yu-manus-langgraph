"""S3-T1（WS-RUN）单测：并发任务隔离、检索/工具/测试同根、容器无 .git 与异常退出恢复。"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from app.config import Settings
from app.execution.docker_runner import prepare_isolated_workspace_copy
from app.tools.fs_tools import read_file_text
from app.tools.fs_write import write_text_safe
from app.tools.search_tools import clear_search_index_cache, semantic_search_text
from app.tools.shell_tools import execute_shell_controlled
from app.workspaces.baseline import BaselineMode
from app.workspaces.isolation import (
    WorkspaceIsolationKind,
    WorkspaceRunManager,
)
from tests.conftest_embed import DeterministicTestEmbedder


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


def _make_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "Tester")
    (repo / "module.py").write_text("TOKEN = 'ORIGINAL_MAIN_TOKEN'\n", encoding="utf-8", newline="\n")
    (repo / "test_mod.py").write_text(
        "import module\n\ndef test_tok():\n    assert module.TOKEN\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(repo, "add", "module.py", "test_mod.py")
    _git(repo, "commit", "-m", "init")


def test_concurrent_runs_write_same_path_isolated_search_and_main_unchanged(
    tmp_path: Path,
) -> None:
    """并发两任务向同一路径写不同内容，互相搜不到对方修改，各自测试绑定同一根，主工作区不变。"""
    clear_search_index_cache()
    repo = tmp_path / "main_repo"
    _make_git_repo(repo)
    orig_text = (repo / "module.py").read_text(encoding="utf-8")

    mgr = WorkspaceRunManager(storage_root=tmp_path / "ws_store")
    rec_a = mgr.create_run_workspace(repo, run_id="run_a", baseline_mode=BaselineMode.WORKING_SNAPSHOT)
    rec_b = mgr.create_run_workspace(repo, run_id="run_b", baseline_mode=BaselineMode.WORKING_SNAPSHOT)

    assert rec_a.isolation_kind == WorkspaceIsolationKind.GIT_WORKTREE
    assert rec_b.isolation_kind == WorkspaceIsolationKind.GIT_WORKTREE
    assert rec_a.isolated_root != rec_b.isolated_root

    barrier = threading.Barrier(2)
    results: dict[str, dict[str, object]] = {}
    emb = DeterministicTestEmbedder()
    s = Settings(search_mode="workspace", write_backup=False)

    def _worker(tag: str, rec, unique_marker: str, other_marker: str) -> None:
        with mgr.scoped_run_workspace(rec):
            w_out = write_text_safe(
                "module.py",
                f"TOKEN = '{unique_marker}'\n",
                settings=s,
            )
            barrier.wait(timeout=10)
            r_out = read_file_text("module.py", settings=s)
            search_self = semantic_search_text(
                unique_marker, top_k=5, settings=s, embedder=emb
            )
            search_other = semantic_search_text(
                other_marker, top_k=5, settings=s, embedder=emb
            )
            shell_res = execute_shell_controlled(
                'python -c "import module; print(module.TOKEN)"',
                settings=s,
                skip_policy_check=True,
            )
            results[tag] = {
                "write": w_out,
                "read": r_out,
                "search_self": search_self,
                "search_other": search_other,
                "shell_stdout": shell_res.stdout.strip(),
                "shell_ok": shell_res.ok,
            }

    t1 = threading.Thread(
        target=_worker,
        args=("A", rec_a, "ALPHA_ONLY_9911", "BETA_ONLY_8822"),
    )
    t2 = threading.Thread(
        target=_worker,
        args=("B", rec_b, "BETA_ONLY_8822", "ALPHA_ONLY_9911"),
    )
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    def _search_body(raw: str) -> str:
        """去掉首行回显的 query='...'，仅检查真实检索命中的正文摘录。"""
        return "\n".join(raw.splitlines()[1:])

    # 各自读、搜、执行命令都只看到自己修改，互相搜不到对方
    assert "ALPHA_ONLY_9911" in str(results["A"]["read"])
    assert "ALPHA_ONLY_9911" in _search_body(str(results["A"]["search_self"]))
    assert "BETA_ONLY_8822" not in _search_body(str(results["A"]["search_other"]))
    assert results["A"]["shell_ok"] is True
    assert results["A"]["shell_stdout"] == "ALPHA_ONLY_9911"

    assert "BETA_ONLY_8822" in str(results["B"]["read"])
    assert "BETA_ONLY_8822" in _search_body(str(results["B"]["search_self"]))
    assert "ALPHA_ONLY_9911" not in _search_body(str(results["B"]["search_other"]))
    assert results["B"]["shell_ok"] is True
    assert results["B"]["shell_stdout"] == "BETA_ONLY_8822"

    # 主工作区完全未被改动
    assert (repo / "module.py").read_text(encoding="utf-8") == orig_text
    assert _git(repo, "status", "--porcelain=v1") == ""

    # 清理 worktree 避免 Windows 临时目录锁
    mgr.remove_workspace_files(rec_a.workspace_id)
    mgr.remove_workspace_files(rec_b.workspace_id)


def test_container_copy_strips_worktree_git_pointer_and_crash_recovery(
    tmp_path: Path,
) -> None:
    """容器仅接收任务副本且不含 .git 指针/目录；模拟异常退出重建管理器仍可找回副本。"""
    repo = tmp_path / "repo2"
    _make_git_repo(repo)
    store = tmp_path / "store2"

    mgr1 = WorkspaceRunManager(storage_root=store)
    rec = mgr1.create_run_workspace(repo, run_id="run_crash_recover")
    work_root = Path(rec.isolated_root)
    assert (work_root / ".git").exists()  # worktree 自身有 .git 指针文件

    # 准备容器副本：绝不可含 .git（既非目录也非 worktree 指针文件）
    container_copy = tmp_path / "container_copy"
    prepare_isolated_workspace_copy(work_root, container_copy)
    assert (container_copy / "module.py").is_file()
    assert not (container_copy / ".git").exists()

    # 模拟进程在写总表前崩溃（删掉 registry.json，只剩 runs/<wid>/meta.json）
    # 同时在 runs/ 下放一个未知目录，验证恢复时绝不误纳未知目录
    mgr1.registry_path.unlink()
    unknown_dir = mgr1.runs_dir / "manual_unknown_dir"
    unknown_dir.mkdir()
    (unknown_dir / "note.txt").write_text("do not touch", encoding="utf-8")

    mgr2 = WorkspaceRunManager(storage_root=store)
    recovered = mgr2.get_by_run_id("run_crash_recover")
    assert recovered is not None
    assert recovered.workspace_id == rec.workspace_id
    assert Path(recovered.isolated_root).is_dir()
    assert mgr2.get("manual_unknown_dir") is None

    mgr2.remove_workspace_files(rec.workspace_id)
