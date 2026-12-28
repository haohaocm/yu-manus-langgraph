"""S5-T0 EVAL-EXPAND 验收：冻结工程题（3 许可仓库 × 5 题）+ 独立保留集审计与双次一致性。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from evals.eng.runner import TaskRun, run_task
from evals.eng.tasks import (
    audit_frozen_suites,
    export_task_bundle,
    load_tasks,
)

FROZEN_TASKS = load_tasks(suite="frozen")
HOLDOUT_TASKS = load_tasks(suite="holdout")
EXPANDED_TASKS = [*FROZEN_TASKS, *HOLDOUT_TASKS]


def _cleanup(run: TaskRun) -> None:
    """清理单次评测产生的临时工作区。"""
    shutil.rmtree(run.workdir, ignore_errors=True)


def test_frozen_and_holdout_suite_structure_and_audit() -> None:
    """首批 3 个许可仓库各 5 题（共 15 题）+ 3 道独立仓库保留题，合规审计必全过。"""
    assert len(load_tasks(suite="regression")) == 12
    assert len(FROZEN_TASKS) == 15
    assert len(HOLDOUT_TASKS) == 3
    assert len(load_tasks(suite="all")) == 30

    audit = audit_frozen_suites()
    assert audit["ok"], f"冻结题库审计失败: {audit['issues']}"
    assert len(audit["frozen_repos"]) == 3
    assert all(len(tids) == 5 for tids in audit["frozen_repos"].values())
    assert audit["overlap_repos"] == []


def test_export_task_bundle_excludes_reference_and_hidden_rules(tmp_path: Path) -> None:
    """导出的对外安全题目包不得包含参考答案、隐藏测试、git 历史或判分规则。"""
    task = FROZEN_TASKS[0]
    bundle = export_task_bundle(task, tmp_path)
    assert (bundle / "task.json").is_file()
    assert (bundle / "repo").is_dir()
    assert not (bundle / "reference").exists()
    assert not (bundle / "hidden_tests").exists()
    assert not (bundle / "repo" / ".git").exists()

    meta = json.loads((bundle / "task.json").read_text(encoding="utf-8"))
    assert meta["id"] == task.id
    assert meta["license"] == "MIT"
    assert meta["pre_fix_commit"]
    assert "reference_answer" not in meta
    assert "forbidden_changes" not in meta


@pytest.mark.parametrize("task", EXPANDED_TASKS, ids=[t.id for t in EXPANDED_TASKS])
def test_expanded_task_noop_fails_and_ref_passes_deterministically(task) -> None:
    """每道冻结/保留题：原版 noop 必失败；参考补丁连续跑两次均通过且 patch_digest 完全一致。"""
    noop_run = run_task(task, mode="noop")
    ref_1 = run_task(task, mode="ref")
    ref_2 = run_task(task, mode="ref")
    try:
        assert not noop_run.passed, f"{task.id} 原版仓库不应直接通过"
        assert ref_1.passed, f"{task.id} 首次参考补丁未通过: {ref_1.grade}"
        assert ref_2.passed, f"{task.id} 二次参考补丁未通过: {ref_2.grade}"
        assert ref_1.patch_digest and ref_1.patch_digest == ref_2.patch_digest
        assert ref_1.grade["changed_files"] == ref_2.grade["changed_files"]
        assert [(c["name"], c["passed"]) for c in ref_1.grade["checks"]] == [
            (c["name"], c["passed"]) for c in ref_2.grade["checks"]
        ]
    finally:
        _cleanup(noop_run)
        _cleanup(ref_1)
        _cleanup(ref_2)
