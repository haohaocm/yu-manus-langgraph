"""S0-T5 EVAL-SPLIT 验收测试：分开决策与评分、冻结补丁、禁用评分驱动重试与旧命令标注。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.routing.invoker import TierInvoker
from app.tools.fs_tools import read_file
from app.tools.fs_write import str_replace
from app.tools.shell_tools import run_shell
from app.tools.local_tools import terminate
from evals.eng import runner
from evals.eng.grader import HIDDEN_DIR_NAME, freeze_patch
from evals.eng.report import build_report, compare, render_markdown
from evals.eng.run_eng import main as run_eng_main
from evals.eng.runner import VisibleTaskInput, apply_reference, run_task, visible_task_input
from evals.eng.tasks import EngTask, load_tasks


class _ReplayScriptLLM(BaseChatModel):
    """固定模型回放器：按共享脚本依次产出工具调用或总结文本，用于验证决策与评分彻底解耦。"""

    shared_script: list[AIMessage]
    cursor: list[int]
    profile_tag: str = ""
    seen_profiles: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "replay-script-fake"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_profiles.append(self.profile_tag)
        idx = self.cursor[0]
        if idx < len(self.shared_script):
            msg = self.shared_script[idx]
            self.cursor[0] = idx + 1
        else:
            msg = AIMessage(content="已完成修复并运行 pytest 通过。")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def bind_tools(self, tools: Any, **kwargs: Any) -> BaseChatModel:
        return self


def _make_synthetic_task(
    root: Path,
    *,
    difficulty: str,
    hidden_test_body: str,
    answer_keywords: list[str] | None = None,
    reference_answer: str = "fixed",
) -> EngTask:
    """在临时目录构造一份完整工程题（含 repo/ 与 hidden_tests/），便于变更 difficulty 与隐藏答案。"""
    tdir = root / f"task_{difficulty}"
    repo = tdir / "repo"
    hdir = tdir / "hidden_tests"
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    hdir.mkdir(parents=True, exist_ok=True)

    (repo / "calc.py").write_text(
        "def inc(x: int) -> int:\n    return x\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import inc\n\ndef test_inc():\n    assert inc(1) == 2\n",
        encoding="utf-8",
        newline="\n",
    )
    (hdir / "test_hidden_calc.py").write_text(
        hidden_test_body, encoding="utf-8", newline="\n"
    )

    return EngTask(
        id="synthetic_inc",
        title="修复 inc 函数",
        difficulty=difficulty,
        category="bugfix",
        prompt="修复 calc.py 中的 inc(x) 使其返回 x + 1，并运行 pytest 验证。",
        dir=tdir,
        max_steps=8,
        answer_keywords=list(answer_keywords or []),
        reference_answer=reference_answer,
    )


def _build_replay_invoker(py_exec: str, *, seen_profiles: list[str]) -> TierInvoker:
    """构造带固定工具序列回放脚本的 TierInvoker：read_file → str_replace → run_shell → terminate。"""
    script = [
        AIMessage(
            content="",
            tool_calls=[{"id": "c1", "name": "read_file", "args": {"path": "calc.py"}}],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "c2",
                    "name": "str_replace",
                    "args": {
                        "path": "calc.py",
                        "old": "def inc(x: int) -> int:\n    return x",
                        "new": "def inc(x: int) -> int:\n    return x + 1",
                    },
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "c3",
                    "name": "run_shell",
                    "args": {"command": f'"{py_exec}" -m pytest -q'},
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "c4",
                    "name": "terminate",
                    "args": {"outcome": "success", "reason": "inc fixed and tested"},
                }
            ],
        ),
        AIMessage(content="已将 calc.py 的 inc 改为 return x + 1，并通过 pytest。"),
    ]
    cursor = [0]

    def factory(profile: str, callbacks: list[Any]) -> BaseChatModel:
        return _ReplayScriptLLM(
            shared_script=script,
            cursor=cursor,
            profile_tag=profile,
            seen_profiles=seen_profiles,
            callbacks=callbacks,
        )

    return TierInvoker(model_factory=factory)


def test_s0t5_visible_task_input_strips_hidden_fields(tmp_path: Path) -> None:
    """VisibleTaskInput 仅暴露运行期可见字段，彻底剥离 difficulty 与隐藏判分规则。"""
    task = load_tasks(["bugfix_off_by_one"])[0]
    vis = visible_task_input(task)
    assert isinstance(vis, VisibleTaskInput)
    assert set(vis.__dataclass_fields__.keys()) == {"task_id", "prompt", "repo_dir", "max_steps"}
    assert not hasattr(vis, "difficulty")
    assert not hasattr(vis, "hidden_tests_dir")
    assert not hasattr(vis, "reference_answer")
    assert not hasattr(vis, "answer_keywords")


def test_s0t5_production_invariant_to_difficulty_and_hidden_answers(
    tmp_path: Path, monkeypatch
) -> None:
    """
    S0-T5 核心验收：固定模型回放，同时改变 difficulty（easy → hard）与隐藏答案（通过 → 失败）。
    production 模式下工具顺序、模型档位、冻结补丁摘要必须完全不变，仅最终评分改变。
    """
    monkeypatch.setenv("PLAN_CLF_ENABLED", "false")
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "false")
    monkeypatch.setenv("COMPLETION_JUDGE_ENABLED", "false")
    monkeypatch.setenv("SHELL_TOOL_ENABLED", "true")
    monkeypatch.setenv("SHELL_TRUST_WORKSPACE", "true")

    task_a = _make_synthetic_task(
        tmp_path / "case_a",
        difficulty="easy",
        hidden_test_body="from calc import inc\n\ndef test_hidden():\n    assert inc(10) == 11\n",
        answer_keywords=[],
        reference_answer="variant A",
    )
    task_b = _make_synthetic_task(
        tmp_path / "case_b",
        difficulty="hard",
        hidden_test_body="from calc import inc\n\ndef test_hidden():\n    assert inc(10) == 999\n",
        answer_keywords=["__secret_hidden_keyword__"],
        reference_answer="variant B",
    )

    tools = [read_file, str_replace, run_shell, terminate]
    profiles_a: list[str] = []
    profiles_b: list[str] = []
    run_a = run_task(
        task_a,
        production=True,
        route_invoker=_build_replay_invoker(sys.executable, seen_profiles=profiles_a),
        tools=tools,
    )
    run_b = run_task(
        task_b,
        production=True,
        route_invoker=_build_replay_invoker(sys.executable, seen_profiles=profiles_b),
        tools=tools,
    )
    try:
        # 1) 工具顺序、模型档位、补丁摘要完全不变
        assert run_a.tool_sequence == ["read_file", "str_replace", "run_shell", "terminate"]
        assert run_a.tool_sequence == run_b.tool_sequence
        assert run_a.route_tier and run_a.route_tier == run_b.route_tier
        assert profiles_a == profiles_b
        assert run_a.patch_digest and run_a.patch_digest == run_b.patch_digest

        # 2) 仅评分结果随隐藏答案变化而不同
        assert run_a.passed is True
        assert run_b.passed is False
        assert run_a.verification == "verified"
        assert run_b.verification == "verified"  # 运行期自检一致，与隐藏评分分开查询

        # 3) 先冻结补丁再在独立副本评分：原运行工作区不应被 _eval_hidden 污染
        assert not (Path(run_a.workdir) / HIDDEN_DIR_NAME).exists()
        assert not (Path(run_b.workdir) / HIDDEN_DIR_NAME).exists()
        assert freeze_patch(task_a.repo_dir, Path(run_a.workdir)).patch_digest == run_a.patch_digest
    finally:
        shutil.rmtree(run_a.workdir, ignore_errors=True)
        shutil.rmtree(run_b.workdir, ignore_errors=True)


def test_s0t5_production_disables_grader_driven_retry(tmp_path: Path, monkeypatch) -> None:
    """production 模式即使隐藏判分失败且传了 escalate=True，也绝不触发评分驱动的线上重跑。"""
    monkeypatch.setenv("PLAN_CLF_ENABLED", "false")
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "false")
    monkeypatch.setenv("COMPLETION_JUDGE_ENABLED", "false")

    task = _make_synthetic_task(
        tmp_path,
        difficulty="easy",
        hidden_test_body="from calc import inc\n\ndef test_hidden():\n    assert inc(1) == 999\n",
    )
    calls: list[VisibleTaskInput] = []

    def fake_prod_agent(visible: VisibleTaskInput, workdir: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append(visible)
        return {
            "status": "completed",
            "end_reason": "done",
            "verification": "unverified",
            "verification_reason": "no edit",
            "answer": "未修改文件",
            "steps": 1,
            "messages": [],
            "route_tier": "low",
            "route_source": "rules",
            "call_records": [{"node": "reason", "profile": "local", "latency_s": 0.2, "cost_cny": 0.0}],
        }

    monkeypatch.setattr(runner, "_run_production_agent", fake_prod_agent)
    run = run_task(task, production=True, escalate=True)
    try:
        assert len(calls) == 1
        assert run.passed is False
        assert run.escalated is False
        assert run.eval_protocol == "production"
        assert run.difficulty_source == "auto"
        assert run.retry_source == "none"
    finally:
        shutil.rmtree(run.workdir, ignore_errors=True)


def test_s0t5_oracle_report_explicitly_labels_difficulty_and_retry_source(monkeypatch) -> None:
    """旧 --route（oracle 对照）报告必须显式标注协议、oracle 难度标签来源与隐藏评分重试来源。"""
    easy_task = load_tasks(["bugfix_off_by_one"])[0]
    seen_diffs: list[str | None] = []

    def fake_oracle_agent(task: EngTask, workdir: Path, difficulty: str | None = None) -> dict[str, Any]:
        seen_diffs.append(difficulty)
        if difficulty == "mid":
            apply_reference(task, workdir)
        return {
            "status": "completed",
            "end_reason": "done",
            "answer": task.reference_answer if difficulty == "mid" else "",
            "steps": 2,
            "messages": [],
            "call_records": [
                {
                    "node": "reason",
                    "profile": "local" if difficulty == "easy" else "cloud",
                    "latency_s": 1.0,
                    "cost_cny": 0.0 if difficulty == "easy" else 0.01,
                }
            ],
        }

    monkeypatch.setattr(runner, "_run_agent", fake_oracle_agent)
    r_esc = run_task(easy_task, route=True, escalate=True)
    r_no_esc = run_task(easy_task, route=True, escalate=False)
    try:
        assert seen_diffs == ["easy", "mid", "easy"]
        assert r_esc.eval_protocol == "oracle"
        assert r_esc.difficulty_source == "oracle_task_label"
        assert r_esc.retry_source == "grader_low_to_mid"
        assert r_esc.escalated is True

        rep_esc = build_report([r_esc], mode="live_route", repeat=1, llm_profile="oracle_route")
        assert rep_esc["eval_protocol"] == "oracle"
        assert rep_esc["difficulty_source"] == "oracle_task_label"
        assert rep_esc["retry_source"] == "grader_low_to_mid"
        md_esc = render_markdown(rep_esc)
        assert "oracle" in md_esc
        assert "已知难度对照" in md_esc
        assert "oracle_task_label" in md_esc
        assert "grader_low_to_mid" in md_esc

        rep_no_esc = build_report([r_no_esc], mode="live_route", repeat=1, llm_profile="oracle_route")
        assert rep_no_esc["retry_source"] == "none"
        md_no_esc = render_markdown(rep_no_esc)
        assert "已关闭评分驱动重跑" in md_no_esc
    finally:
        shutil.rmtree(r_esc.workdir, ignore_errors=True)
        shutil.rmtree(r_no_esc.workdir, ignore_errors=True)


def test_s0t5_production_report_and_legacy_report_compat(tmp_path: Path) -> None:
    """production 报告明确标注无泄露协议；旧版无协议字段的 JSON 报告仍可渲染和对比。"""
    prod_run = runner.TaskRun(
        task_id="bugfix_off_by_one",
        difficulty="easy",
        category="bugfix",
        attempt=1,
        mode="live",
        passed=True,
        status="completed",
        route_tier="low",
        eval_protocol="production",
        difficulty_source="auto",
        retry_source="none",
        patch_digest="abcdef1234567890",
        metrics={"steps": 4, "tool_calls_total": 4, "route_cost_cny": 0.0, "route_local_calls": 2, "route_cloud_calls": 0},
        grade={"passed": True, "checks": [], "changed_files": ["pager.py"]},
    )
    rep = build_report([prod_run], mode="live_production", repeat=1, llm_profile="production(local+cloud)")
    assert rep["eval_protocol"] == "production"
    assert rep["difficulty_source"] == "auto"
    assert rep["retry_source"] == "none"
    md = render_markdown(rep)
    assert "production" in md and "先冻结补丁再独立评分" in md and "auto" in md and "none" in md

    # 旧 JSON 报告（无 eval_protocol / difficulty_source / retry_source）兼容读取与对比
    legacy_report = {
        "run_at": "2026-12-23 12:00:00",
        "mode": "live_route",
        "repeat": 1,
        "summary": {
            "runs_total": 1,
            "runs_passed": 0,
            "run_pass_rate": 0.0,
            "tasks_total": 1,
            "tasks_pass_at_k": 0,
            "task_pass_rate": 0.0,
            "avg_steps": 6.0,
            "avg_tool_calls": 5.0,
            "failure_counts": {"tests_failed": 1},
            "per_task": {
                "bugfix_off_by_one": {"difficulty": "easy", "category": "bugfix", "attempts": 1, "passes": 0, "pass_at_k": False}
            },
        },
        "results": [],
    }
    legacy_md = render_markdown(legacy_report)
    assert "oracle" in legacy_md and "oracle_task_label" in legacy_md
    diff_cmp = compare(legacy_report, rep)
    assert diff_cmp is not None and diff_cmp["fixed"] == ["bugfix_off_by_one"]


def test_s0t5_cli_rejects_route_and_production_together(capsys) -> None:
    """CLI 同时传 --route 与 --production 应明确报冲突并返回非零退出码。"""
    rc = run_eng_main(["--route", "--production"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "冲突" in out
