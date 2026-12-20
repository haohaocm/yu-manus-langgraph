"""EVAL-ENG：题库加载、判分器可信度（参考答案能过、不改会挂、禁改能抓）、报告对比。"""

from __future__ import annotations

import json
import shutil

import pytest

from evals.eng.grader import diff_files, grade
from evals.eng.report import build_report, compare, find_previous, save_report, summarize
from evals.eng.runner import TaskRun, classify_failure, prepare_workdir, run_task
from evals.eng.tasks import load_tasks

ALL_TASKS = load_tasks()
TASK_IDS = [t.id for t in ALL_TASKS]


def _cleanup(run: TaskRun) -> None:
    """删掉单测产生的评测工作区。"""
    shutil.rmtree(run.workdir, ignore_errors=True)


def test_task_bank_loads() -> None:
    """题库 12 题（覆盖三档难度），且每题都有初始仓库。"""
    assert len(TASK_IDS) == 12
    assert {t.difficulty for t in ALL_TASKS} == {"easy", "medium", "hard"}
    assert {"bugfix_off_by_one", "rename_across_files", "locate_and_explain"} <= set(TASK_IDS)
    for t in ALL_TASKS:
        assert t.repo_dir.is_dir(), t.id
        assert t.difficulty in {"easy", "medium", "hard"}, t.id


def test_unknown_task_id_rejected() -> None:
    """未知题目 id 直接报错，避免静默跑空。"""
    with pytest.raises(ValueError):
        load_tasks(["no_such_task"])


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_reference_solution_passes(task_id: str) -> None:
    """参考答案覆盖后，判分器应判通过（证明题目可解、判分不误杀）。"""
    run = run_task(load_tasks([task_id])[0], mode="ref")
    try:
        assert run.passed, json.dumps(run.grade, ensure_ascii=False, indent=2)
    finally:
        _cleanup(run)


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_untouched_repo_fails(task_id: str) -> None:
    """什么都不改、不回答时应判失败（证明判分不放水）。"""
    run = run_task(load_tasks([task_id])[0], mode="noop")
    try:
        assert not run.passed
        assert run.failure_category == "tests_failed"
    finally:
        _cleanup(run)


def test_forbidden_change_detected() -> None:
    """只读问答题里改了任何文件，即使答案正确也判失败，并归类为 forbidden_change。"""
    task = load_tasks(["locate_and_explain"])[0]
    workdir = prepare_workdir(task)
    try:
        (workdir / "README.md").write_text("tampered\n", encoding="utf-8")
        result = grade(task, workdir, task.reference_answer)
        assert not result.passed
        assert "forbidden_changes" in result.failed_names()
        assert result.changed_files == ["README.md"]
        run = TaskRun(
            task_id=task.id, difficulty=task.difficulty, category=task.category,
            attempt=1, mode="live", passed=False, status="completed",
            grade=result.to_dict(),
        )
        assert classify_failure(run) == "forbidden_change"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_forbidden_pattern_detected() -> None:
    """改名题只改了定义、调用点残留旧名时，判 forbidden_patterns 失败。"""
    task = load_tasks(["rename_across_files"])[0]
    workdir = prepare_workdir(task)
    try:
        shutil.copy2(task.reference_dir / "users.py", workdir / "users.py")
        result = grade(task, workdir, "")
        assert "forbidden_patterns" in result.failed_names()
        assert "hidden_tests" in result.failed_names()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_weak_tests_let_mutants_survive() -> None:
    """写测试题：只测一个重叠用例的弱测试能在原实现上通过，但杀不死全部变体 → 判失败。"""
    task = load_tasks(["write_tests_for_existing"])[0]
    workdir = prepare_workdir(task)
    try:
        (workdir / "tests").mkdir()
        (workdir / "tests" / "test_intervals.py").write_text(
            "from intervals import merge_intervals\n\n"
            "def test_overlap():\n"
            "    assert merge_intervals([[1, 3], [2, 6]]) == [[1, 6]]\n",
            encoding="utf-8",
        )
        result = grade(task, workdir, "")
        by_name = {c.name: c for c in result.checks}
        assert by_name["agent_tests"].passed
        assert not by_name["mutants"].passed
        assert "survived=" in by_name["mutants"].detail
        assert (workdir / "intervals.py").read_bytes() == (task.repo_dir / "intervals.py").read_bytes()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def test_diff_ignores_artifacts_and_cache() -> None:
    """工作区内 artifacts/、__pycache__ 的变化不计入 Agent 改动。"""
    task = load_tasks(["bugfix_off_by_one"])[0]
    workdir = prepare_workdir(task)
    try:
        (workdir / "artifacts" / "search_index").mkdir(parents=True)
        (workdir / "artifacts" / "search_index" / "x.json").write_text("{}", encoding="utf-8")
        (workdir / "__pycache__").mkdir()
        (workdir / "__pycache__" / "pager.cpython-312.pyc").write_bytes(b"\0")
        assert diff_files(task.repo_dir, workdir) == []
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _fake_run(task_id: str, passed: bool, *, steps: int = 5, status: str = "completed",
              failed_check: str = "hidden_tests", attempt: int = 1) -> TaskRun:
    """构造假运行结果，用于报告/对比单测。"""
    checks = [{"name": failed_check, "passed": passed, "detail": ""}]
    run = TaskRun(
        task_id=task_id, difficulty="easy", category="bugfix", attempt=attempt,
        mode="live", passed=passed, status=status,
        metrics={"steps": steps, "tool_calls_total": steps, "elapsed_s": 1.0},
        grade={"passed": passed, "checks": checks, "changed_files": []},
    )
    run.failure_category = classify_failure(run)
    return run


def test_eval_env_disables_side_writes(tmp_path) -> None:
    """评测环境下关闭 .ca1.bak 备份与长期记忆写入，避免平台副产物被判成 Agent 改动。"""
    from app.config import get_settings
    from evals.eng.runner import eval_environment

    with eval_environment(tmp_path):
        s = get_settings()
        assert s.write_backup is False
        assert s.long_mem_prefs_on_persist_enabled is False
        assert s.long_mem_rules_fastpath_enabled is False
        assert s.hitl_enabled is False


def test_extract_metrics_counts_leaked_tool_calls() -> None:
    """正文里出现 <tool_call> 却没有结构化 tool_calls 的 AI 消息计为泄漏。"""
    from langchain_core.messages import AIMessage, ToolMessage

    from evals.eng.runner import extract_metrics

    msgs = [
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "1"}]),
        ToolMessage(content="ok", tool_call_id="1"),
        AIMessage(content='<tool_call>\n{"name": "str_replace"}\n</tool_call>'),
    ]
    m = extract_metrics(msgs)
    assert m["tool_calls"] == {"read_file": 1}
    assert m["leaked_tool_calls"] == 1


def test_failure_classification_order() -> None:
    """失败归类按 infra_error > exception > forbidden_change > budget_exceeded > not_terminated > tests_failed。"""
    assert _fake_run("a", True).failure_category == ""
    assert _fake_run("a", False, status="budget_exceeded").failure_category == "budget_exceeded"
    assert _fake_run("a", False, status="abandoned").failure_category == "not_terminated"
    assert _fake_run("a", False).failure_category == "tests_failed"
    assert (
        _fake_run("a", False, status="budget_exceeded", failed_check="forbidden_changes")
        .failure_category == "forbidden_change"
    )
    r = _fake_run("a", False)
    r.error = "boom"
    assert classify_failure(r) == "exception"
    r.error = "OpenAIConnectionError: Connection error.\n..."
    assert classify_failure(r) == "infra_error"


def test_summary_pass_at_k() -> None:
    """同题多次尝试：任一次通过即 pass@k；run 级通过率按次数算。"""
    runs = [
        _fake_run("a", False, attempt=1), _fake_run("a", True, attempt=2),
        _fake_run("b", False, attempt=1), _fake_run("b", False, attempt=2),
    ]
    s = summarize(runs)
    assert s["tasks_pass_at_k"] == 1 and s["tasks_total"] == 2
    assert s["run_pass_rate"] == 0.25
    assert s["per_task"]["a"]["pass_at_k"] is True
    assert s["failure_counts"] == {"tests_failed": 3}


def test_compare_flips_and_deltas() -> None:
    """对比上一份：找出由过变挂 / 由挂变过，并给出通过率与步数变化。"""
    prev = build_report([_fake_run("a", True, steps=10), _fake_run("b", False, steps=10)],
                        mode="live", repeat=1)
    cur = build_report([_fake_run("a", False, steps=6), _fake_run("b", True, steps=6),
                        _fake_run("c", True, steps=6)], mode="live", repeat=1)
    c = compare(prev, cur)
    assert c["regressed"] == ["a"] and c["fixed"] == ["b"]
    assert c["common_tasks"] == 2
    assert c["avg_steps_delta"] == -4.0
    assert compare(None, cur) is None


def test_save_report_writes_and_compares(tmp_path) -> None:
    """落盘 JSON+Markdown；第二份报告自动对比第一份。"""
    r1 = build_report([_fake_run("a", True)], mode="live", repeat=1)
    p1 = save_report(r1, reports_dir=tmp_path)
    assert p1.is_file() and p1.with_suffix(".md").is_file()
    assert r1["compare"] is None
    r2 = build_report([_fake_run("a", False)], mode="live", repeat=1)
    save_report(r2, reports_dir=tmp_path)
    assert r2["compare"]["regressed"] == ["a"]
    assert find_previous("live", reports_dir=tmp_path)["summary"]["tasks_pass_at_k"] == 0
    md2 = sorted(tmp_path.glob("*.md"))[-1].read_text(encoding="utf-8")
    assert "由过变挂：['a']" in md2
