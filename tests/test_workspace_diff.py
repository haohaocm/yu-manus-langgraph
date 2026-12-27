"""S3-T2（WS-DIFF）单测：文件工具与命令变更全捕获、增删改重命名二进制及干净基线重放。"""

from __future__ import annotations

import shutil
from pathlib import Path

from app.config import Settings
from app.tools.fs_write import write_text_safe
from app.tools.shell_tools import execute_shell_controlled
from app.workspaces.baseline import BaselineMode, sha256_bytes
from app.workspaces.diff_review import (
    FileChangeKind,
    build_workspace_diff,
    export_patch_bundle,
    replay_patch_bundle,
)
from app.workspaces.isolation import WorkspaceRunManager


def test_diff_captures_tool_and_shell_changes_and_replays_cleanly(
    tmp_path: Path,
) -> None:
    """覆盖文件工具写入 + Shell 修改/删除/重命名/二进制，导出补丁在干净基线重放摘要完全一致。"""
    src = tmp_path / "project"
    src.mkdir()
    (src / "mod.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    (src / "old_name.py").write_text("def helper():\n    return 'keep'\n", encoding="utf-8", newline="\n")
    (src / "obsolete.txt").write_text("remove me\n", encoding="utf-8", newline="\n")
    (src / "logo.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03")

    # 预先保留一份一模一样的干净基线副本，用来验证补丁重放
    clean_replay_target = tmp_path / "clean_replay"
    shutil.copytree(src, clean_replay_target)

    mgr = WorkspaceRunManager(storage_root=tmp_path / "store")
    rec = mgr.create_run_workspace(
        src,
        run_id="run_diff_1",
        baseline_mode=BaselineMode.WORKING_SNAPSHOT,
    )
    mgr.update_record(rec.workspace_id, verification_state="verified", verification_reason="pytest green")

    s = Settings(write_backup=False)
    with mgr.scoped_run_workspace(rec):
        # 1) 文件工具修改 + 新增
        write_text_safe("mod.py", "X = 2\nY = 3\n", settings=s)
        write_text_safe("added_by_tool.py", "CREATED = True\n", settings=s)

        # 2) Shell 命令：重命名 old_name.py -> new_name.py、删除 obsolete.txt、改写二进制 logo.bin
        sh_res = execute_shell_controlled(
            'python -c "import os, pathlib; '
            "os.rename('old_name.py', 'new_name.py'); "
            "os.remove('obsolete.txt'); "
            "pathlib.Path('logo.bin').write_bytes(b'\\x89PNG\\r\\n\\x1a\\n\\xff\\xfe\\xfd\\x00')\"",
            settings=s,
            skip_policy_check=True,
        )
        assert sh_res.ok is True

    report = build_workspace_diff(mgr, rec.workspace_id)
    assert report.verification_state == "verified"
    assert report.summary["total"] == 5
    assert report.summary["modified"] == 2  # mod.py + logo.bin
    assert report.summary["added"] == 1
    assert report.summary["deleted"] == 1
    assert report.summary["renamed"] == 1
    assert report.summary["binary"] == 1

    by_path = {f.rel_path: f for f in report.files}
    assert by_path["mod.py"].change_kind == FileChangeKind.MODIFIED
    assert "+X = 2" in by_path["mod.py"].unified_diff
    assert by_path["added_by_tool.py"].change_kind == FileChangeKind.ADDED
    assert by_path["obsolete.txt"].change_kind == FileChangeKind.DELETED
    assert by_path["new_name.py"].change_kind == FileChangeKind.RENAMED
    assert by_path["new_name.py"].old_path == "old_name.py"
    assert by_path["logo.bin"].is_binary is True
    assert by_path["logo.bin"].display_kind == "binary"
    assert "Binary files" in by_path["logo.bin"].unified_diff

    # 导出补丁包并在干净基线上重放
    bundle_path = tmp_path / "exported_patch.json"
    bundle = export_patch_bundle(mgr, rec.workspace_id, output_path=bundle_path)
    assert bundle_path.is_file()
    # 全量导出后，未导出标记置 False
    assert mgr.get(rec.workspace_id).has_unexported_artifacts is False

    replay = replay_patch_bundle(bundle_path, clean_replay_target)
    assert replay.ok is True, replay.errors

    # 逐文件摘要与隔离工作区完全一致
    work_root = Path(rec.isolated_root)
    assert not (clean_replay_target / "obsolete.txt").exists()
    assert not (clean_replay_target / "old_name.py").exists()
    for rel in ("mod.py", "added_by_tool.py", "new_name.py", "logo.bin"):
        expected_sha = sha256_bytes((work_root / rel).read_bytes())
        actual_sha = sha256_bytes((clean_replay_target / rel).read_bytes())
        assert actual_sha == expected_sha
        assert replay.verified_digests[rel] == expected_sha


def test_partial_selection_export_keeps_unselected_untouched(tmp_path: Path) -> None:
    """支持按文件选择导出子集：未选中的文件在重放目标中保持基线不变。"""
    src = tmp_path / "proj_sel"
    src.mkdir()
    (src / "a.py").write_text("A = 1\n", encoding="utf-8", newline="\n")
    (src / "b.py").write_text("B = 1\n", encoding="utf-8", newline="\n")
    replay_dir = tmp_path / "replay_sel"
    shutil.copytree(src, replay_dir)

    mgr = WorkspaceRunManager(storage_root=tmp_path / "store_sel")
    rec = mgr.create_run_workspace(src, run_id="run_sel")
    s = Settings(write_backup=False)
    with mgr.scoped_run_workspace(rec):
        write_text_safe("a.py", "A = 100\n", settings=s)
        write_text_safe("b.py", "B = 200\n", settings=s)

    bundle = export_patch_bundle(mgr, rec.workspace_id, selected_paths=["a.py"])
    assert bundle.selected_paths == ["a.py"]
    # 仅部分导出，仍保留 has_unexported_artifacts=True
    assert mgr.get(rec.workspace_id).has_unexported_artifacts is True

    res = replay_patch_bundle(bundle, replay_dir)
    assert res.ok is True
    assert (replay_dir / "a.py").read_text(encoding="utf-8") == "A = 100\n"
    assert (replay_dir / "b.py").read_text(encoding="utf-8") == "B = 1\n"
