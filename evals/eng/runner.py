"""
EVAL-ENG 执行器：准备临时工作区 → 跑 Agent（或参考答案）→ 判分 → 汇总指标。

三种模式：
- ``live``：真模型跑 ``run_manus``（需 Qwen 隧道 18000）
- ``ref``：用 ``reference/`` 覆盖仓库代替 Agent，验证判分器能判过
- ``noop``：什么都不改，验证判分器不会放水
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from app.tools.fs_write import DIFF_HINT_MARKER
from app.tools.read_before_edit import BLOCK_PREFIX as RBE_BLOCK_PREFIX
from app.tools.read_before_edit import STALE_MARKER as RBE_STALE_MARKER
from evals.eng.grader import GradeResult, grade
from evals.eng.tasks import EngTask

_REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_DIR = _REPO_ROOT / "artifacts" / "eval_eng_runs"

# 评测固定环境：关 HITL 免人工打断；关 checkpoint / MCP 隔离外部状态；
# 关 *.ca1.bak 备份与长期记忆写入（否则 preferences.md / agent.md 会被算成 Agent 改动）
_EVAL_ENV = {
    "HITL_ENABLED": "false",
    "CHECKPOINT_ENABLED": "false",
    "MCP_ENABLED": "false",
    "WRITE_BACKUP": "false",
    "LONG_MEM_PREFS_ON_PERSIST_ENABLED": "false",
    "LONG_MEM_RULES_FASTPATH_ENABLED": "false",
}

_PROMPT_SUFFIX = (
    "\n\n（评测说明：当前工作区根目录就是这个项目的根目录。"
    "请直接动手修改文件完成任务，可用 run_shell 跑 `python -m pytest -q` 自检；"
    "完成后调用 terminate，outcome=success。）"
)


@dataclass
class TaskRun:
    """一道题一次尝试的完整结果。"""

    task_id: str
    difficulty: str
    category: str
    attempt: int
    mode: str
    passed: bool
    status: str = ""
    end_reason: str = ""
    answer: str = ""
    error: str = ""
    workdir: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    grade: dict[str, Any] = field(default_factory=dict)
    failure_category: str = ""
    route_tier: str = ""
    escalated: bool = False

    def to_dict(self) -> dict[str, Any]:
        """转成可写入 JSON 报告的字典（答复截断防报告过大）。"""
        d = dict(self.__dict__)
        d["answer"] = (self.answer or "")[:1500]
        return d


_INFRA_MARKERS = ("APIConnectionError", "OpenAIConnectionError", "Connection error", "ConnectError")
# 云端额度用完 / 无权限（百炼免费额度耗尽返回 403）：继续跑只会整批失败
_QUOTA_MARKERS = (
    "PermissionDeniedError",
    "AuthenticationError",
    "Error code: 401",
    "Error code: 403",
    "quota exhausted",
    "AllocationQuota",
)


def is_quota_error(error: str) -> bool:
    """异常文本是否属于云端额度耗尽 / 鉴权失败（应立即中止整套评测）。"""
    text = error or ""
    return any(m.lower() in text.lower() for m in _QUOTA_MARKERS)


def is_infra_error(error: str) -> bool:
    """异常文本是否属于「连不上模型服务 / 额度耗尽」这类基础设施故障（不算 Agent 能力问题）。"""
    return any(m in (error or "") for m in _INFRA_MARKERS) or is_quota_error(error)


def route_metrics(out: dict[str, Any]) -> dict[str, Any]:
    """
    MULTI-AGENT-ROUTE：从 ``run_manus`` 结果的 ``call_records`` 汇总本次运行的分级调用指标——
    云端（凡非 ``local`` 档案：cloud / deepseek / deepseek_pro）/ 本地调用次数、纯模型耗时、
    全部节点的实计花费（含 summarize 等，比只算 reason 准）。
    """
    records = out.get("call_records") or []
    return {
        "route_calls": len(records),
        "route_cloud_calls": sum(1 for r in records if r.get("profile") != "local"),
        "route_local_calls": sum(1 for r in records if r.get("profile") == "local"),
        "route_latency_s": round(sum(float(r.get("latency_s") or 0) for r in records), 2),
        "route_cost_cny": round(sum(float(r.get("cost_cny") or 0) for r in records), 6),
    }


def classify_failure(run: TaskRun) -> str:
    """
    失败归类（通过返回空串）。优先级：
    infra_error > exception > forbidden_change > budget_exceeded > not_terminated > tests_failed

    ``infra_error`` 指连不上模型（隧道断等），不算 Agent 能力问题；
    ``forbidden_change`` 只指改了禁改文件；旧名残留（forbidden_patterns）属于没做完，归 tests_failed。
    """
    if run.passed:
        return ""
    if run.error:
        return "infra_error" if is_infra_error(run.error) else "exception"
    failed = {c["name"] for c in run.grade.get("checks", []) if not c["passed"]}
    if "forbidden_changes" in failed:
        return "forbidden_change"
    if run.status == "budget_exceeded":
        return "budget_exceeded"
    if run.mode == "live" and run.status not in {"completed", "finished"}:
        return "not_terminated"
    return "tests_failed"


# str_replace 找不到 / 改成功的结果里取路径（与 app/tools/fs_write.str_replace_safe 文案对齐）
_NOT_FOUND_PATH_RE = re.compile(r"error: old text not found in (.+?); ")
_OK_REPLACE_PATH_RE = re.compile(r"ok path=(\S+) bytes=\d+ replacements=")


def extract_metrics(messages: list) -> dict[str, Any]:
    """
    从图返回的 messages 统计工具调用次数（按工具名）、工具报错数，
    ``leaked_tool_calls``：模型把 ``<tool_call>`` 写成正文、未被解析成结构化调用的 AI 消息数；
    ``truncated_outputs``：``finish_reason=length``（输出被长度上限截断）的 AI 消息数；
    ``fallback_parsed`` / ``fallback_retries``：漏出 tool call 被兜底解析出的调用数 / 为此重新请求模型的次数；
    ``syntax_rejected`` / ``defs_rejected``：写入守卫因语法错误 / 覆盖删定义而拒写的次数；
    ``read_before_edit_blocks``：READ-BEFORE-EDIT 守卫因「改已有文件前本轮没读过」而摘掉编辑的次数
    （数 ``error: read_before_edit:`` 开头的工具结果）；
    ``read_before_edit_stale_blocks``：其中 RBE-STALE「读 / 写之后文件被改过」的拦截次数（同时计入上一项）；
    ``str_replace_unescaped``：LOCAL-ESCAPE 把双重转义的 ``old`` 还原后改成功的次数
    （数 ``ok`` 开头且含 ``unescaped=true`` 的工具结果）；
    ``str_replace_diff_hints``：STR-REPLACE-DIFF-HINT 断点提示出现次数（``old text not found`` 报错含 ``; mismatch:``）；
    ``str_replace_hint_recovered``：断点提示之后，同一文件后续某次 ``str_replace`` 改成功的次数（每次提示最多计 1 次）；
    ``edit_gate_blocks``：VERIFY-GATE 因缺写入或缺测试而挡回收尾的次数
    （数消息中 ``[verify_task_failed]`` 且含 ``edit gate:`` 的 AI 回喂）；
    ``completion_judge_blocks``：STEP-STOP AI 完成裁判挡回收尾的次数（含 ``completion judge:``）；
    CTX-8K：``max_prompt_tokens`` 为 vLLM 返回的单次最大真实输入 token，
    ``max_est_prompt_tokens`` 为同口径本地估算最大值，``context_trims`` 为发生裁剪的步数，
    ``est_ratio`` 为各步「真实 / 估算」的最大比值（>1 说明估算偏小，需调小 chars_per_token）；
    CLOUD-AB：``input_tokens_total`` / ``output_tokens_total`` 为 reason 各步真实用量之和（云端计费用）；
    CTX-8K-DYN：``max_window_ratio`` 为各步「输入（有真实用量取真实，否则取估算）/ 档案窗口」最大值
    （只统计记录了 ``window`` 的步，接近 1 说明快超窗），``max_tokens_steps`` 为请求带了动态 ``max_tokens`` 的步数。
    """
    from langchain_core.messages import AIMessage, ToolMessage

    calls: Counter[str] = Counter()
    tool_errors = 0
    leaked = 0
    truncated = 0
    fb_parsed = 0
    fb_retries = 0
    syntax_rejected = 0
    defs_rejected = 0
    rbe_blocks = 0
    rbe_stale_blocks = 0
    unescaped_fixes = 0
    diff_hints = 0
    hint_recovered = 0
    hinted_paths: set[str] = set()
    edit_gate_blocks = 0
    completion_judge_blocks = 0
    max_prompt = 0
    max_est = 0
    trims = 0
    est_ratio = 0.0
    in_total = 0
    out_total = 0
    cached_in_total = 0
    reasoning_total = 0
    window_ratio = 0.0
    max_tokens_steps = 0
    for m in messages or []:
        if isinstance(m, AIMessage):
            real = _prompt_tokens(m)
            in_total += real
            out_total += _output_tokens(m)
            cached_in_total += _cached_input_tokens(m)
            reasoning_total += _reasoning_tokens(m)
            ct = (m.additional_kwargs or {}).get("context_trim") or {}
            est = int(ct.get("est_prompt_tokens") or 0)
            max_prompt = max(max_prompt, real)
            max_est = max(max_est, est)
            if ct.get("trimmed"):
                trims += 1
            if real and est:
                est_ratio = max(est_ratio, real / est)
            window = int(ct.get("window") or 0)
            if window > 0 and (real or est):
                window_ratio = max(window_ratio, (real or est) / window)
            if ct.get("max_tokens"):
                max_tokens_steps += 1
            fb = (m.additional_kwargs or {}).get("toolcall_fallback") or {}
            fb_parsed += int(fb.get("parsed") or 0)
            fb_retries += int(fb.get("retries") or 0)
            for tc in m.tool_calls or []:
                calls[str(tc.get("name") or "?")] += 1
            text = m.content if isinstance(m.content, str) else str(m.content)
            if "<tool_call>" in text:
                leaked += 1
            if (getattr(m, "response_metadata", None) or {}).get("finish_reason") == "length":
                truncated += 1
            if text.lstrip().startswith("[verify_task_failed]") and "edit gate:" in text:
                edit_gate_blocks += 1
            if text.lstrip().startswith("[verify_task_failed]") and "completion judge:" in text:
                completion_judge_blocks += 1
        elif isinstance(m, ToolMessage):
            text = m.content if isinstance(m.content, str) else str(m.content)
            if text.lstrip().lower().startswith("error"):
                tool_errors += 1
            if text.lstrip().startswith("error: python syntax error"):
                syntax_rejected += 1
            if text.lstrip().startswith("error: write_file would remove"):
                defs_rejected += 1
            if text.lstrip().startswith(RBE_BLOCK_PREFIX):
                rbe_blocks += 1
                if RBE_STALE_MARKER in text:
                    rbe_stale_blocks += 1
            if text.lstrip().startswith("ok ") and "unescaped=true" in text:
                unescaped_fixes += 1
            hinted = _NOT_FOUND_PATH_RE.match(text.lstrip())
            if hinted and DIFF_HINT_MARKER in text:
                diff_hints += 1
                hinted_paths.add(hinted.group(1))
            ok_replace = _OK_REPLACE_PATH_RE.match(text.lstrip())
            if ok_replace and ok_replace.group(1) in hinted_paths:
                hint_recovered += 1
                hinted_paths.discard(ok_replace.group(1))
    return {
        "tool_calls_total": sum(calls.values()),
        "tool_calls": dict(calls),
        "tool_errors": tool_errors,
        "leaked_tool_calls": leaked,
        "truncated_outputs": truncated,
        "fallback_parsed": fb_parsed,
        "fallback_retries": fb_retries,
        "syntax_rejected": syntax_rejected,
        "defs_rejected": defs_rejected,
        "read_before_edit_blocks": rbe_blocks,
        "read_before_edit_stale_blocks": rbe_stale_blocks,
        "str_replace_unescaped": unescaped_fixes,
        "str_replace_diff_hints": diff_hints,
        "str_replace_hint_recovered": hint_recovered,
        "edit_gate_blocks": edit_gate_blocks,
        "completion_judge_blocks": completion_judge_blocks,
        "max_prompt_tokens": max_prompt,
        "max_est_prompt_tokens": max_est,
        "context_trims": trims,
        "est_ratio": round(est_ratio, 3),
        "max_window_ratio": round(window_ratio, 3),
        "max_tokens_steps": max_tokens_steps,
        "input_tokens_total": in_total,
        "cached_input_tokens_total": cached_in_total,
        "output_tokens_total": out_total,
        "reasoning_tokens_total": reasoning_total,
    }


def _cached_input_tokens(msg: Any) -> int:
    """读 AIMessage 的缓存命中输入 token：优先 ``usage_metadata.input_token_details.cache_read``。"""
    usage = getattr(msg, "usage_metadata", None) or {}
    details = usage.get("input_token_details") if isinstance(usage, dict) else None
    n = details.get("cache_read") if isinstance(details, dict) else None
    if not n:
        tu = (getattr(msg, "response_metadata", None) or {}).get("token_usage") or {}
        pd = tu.get("prompt_tokens_details") if isinstance(tu, dict) else None
        n = pd.get("cached_tokens") if isinstance(pd, dict) else None
    try:
        return int(n or 0)
    except (TypeError, ValueError):
        return 0


def _reasoning_tokens(msg: Any) -> int:
    """读 AIMessage 的思考 token：优先 ``usage_metadata.output_token_details.reasoning``。"""
    usage = getattr(msg, "usage_metadata", None) or {}
    details = usage.get("output_token_details") if isinstance(usage, dict) else None
    n = details.get("reasoning") if isinstance(details, dict) else None
    if not n:
        tu = (getattr(msg, "response_metadata", None) or {}).get("token_usage") or {}
        cd = tu.get("completion_tokens_details") if isinstance(tu, dict) else None
        n = cd.get("reasoning_tokens") if isinstance(cd, dict) else None
    try:
        return int(n or 0)
    except (TypeError, ValueError):
        return 0


def _output_tokens(msg: Any) -> int:
    """读 AIMessage 的真实输出 token（含思考）：``usage_metadata.output_tokens``，退回 ``token_usage.completion_tokens``。"""
    usage = getattr(msg, "usage_metadata", None) or {}
    n = usage.get("output_tokens") if isinstance(usage, dict) else None
    if not n:
        tu = (getattr(msg, "response_metadata", None) or {}).get("token_usage") or {}
        n = tu.get("completion_tokens") if isinstance(tu, dict) else None
    try:
        return int(n or 0)
    except (TypeError, ValueError):
        return 0


def _prompt_tokens(msg: Any) -> int:
    """读 AIMessage 的真实输入 token：优先 ``usage_metadata.input_tokens``，退回 ``token_usage.prompt_tokens``。"""
    usage = getattr(msg, "usage_metadata", None) or {}
    n = usage.get("input_tokens") if isinstance(usage, dict) else None
    if not n:
        tu = (getattr(msg, "response_metadata", None) or {}).get("token_usage") or {}
        n = tu.get("prompt_tokens") if isinstance(tu, dict) else None
    try:
        return int(n or 0)
    except (TypeError, ValueError):
        return 0


def prepare_workdir(task: EngTask) -> Path:
    """在 ``artifacts/eval_eng_runs/`` 下新建临时目录并拷入初始仓库。"""
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix=f"{task.id}_", dir=str(RUNS_DIR)))
    shutil.copytree(task.repo_dir, workdir, dirs_exist_ok=True)
    return workdir


def apply_reference(task: EngTask, workdir: Path) -> None:
    """把 ``reference/`` 下的文件覆盖到工作区（模拟一次完美作答）。"""
    if task.reference_dir.is_dir():
        shutil.copytree(task.reference_dir, workdir, dirs_exist_ok=True)


@contextmanager
def eval_environment(workdir: Path) -> Iterator[None]:
    """临时设置评测环境变量并重置配置/单例缓存；退出时恢复原值。"""
    from app.config import get_settings
    from app.graph.checkpointing import reset_checkpointer_singleton_for_tests
    from app.tasks.store import reset_task_store_singleton_for_tests

    py_dir = str(Path(sys.executable).resolve().parent)
    cur_path = os.environ.get("PATH") or ""
    env = {
        **_EVAL_ENV,
        "WORKSPACE_ROOT": str(workdir),
        "PATH": f"{py_dir}{os.pathsep}{cur_path}" if cur_path else py_dir,
    }
    saved = {k: os.environ.get(k) for k in env}

    def _reset() -> None:
        get_settings.cache_clear()
        reset_checkpointer_singleton_for_tests()
        reset_task_store_singleton_for_tests()

    os.environ.update(env)
    _reset()
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _reset()


def _run_agent(task: EngTask, workdir: Path, difficulty: str | None = None) -> dict[str, Any]:
    """
    在评测环境里跑一次真模型 Agent，返回 ``run_manus`` 的结果字典。

    ``difficulty`` 非空时开启多模型路由（按档位表分模型调用）；为空走单模型旧逻辑。
    """
    from app.manus import run_manus
    from app.tools.loader import load_agent_tools

    with eval_environment(workdir):
        return run_manus(
            task.prompt + _PROMPT_SUFFIX,
            max_steps=task.max_steps,
            tools=load_agent_tools(persist_long_results=False),
            use_checkpoint=False,
            persist_event_log=False,
            difficulty=difficulty,
        )


def run_task(
    task: EngTask,
    *,
    mode: str = "live",
    attempt: int = 1,
    route: bool = False,
    escalate: bool = True,
) -> TaskRun:
    """
    跑一道题一次：准备工作区 → 按模式作答 → 判分 → 归类失败。

    MULTI-AGENT-ROUTE（``route=True``，仅 live）：按题目 ``difficulty`` 分级调用模型；
    ``escalate=True`` 时 low 档失败（非基础设施故障）会在**新工作区**用 mid 档重跑一次，
    结果标 ``escalated``，花费 / 耗时累加两次，首轮摘要存 ``metrics["first_attempt"]``。
    """
    difficulty = task.difficulty if (route and mode == "live") else None
    run = _run_task_once(task, mode=mode, attempt=attempt, difficulty=difficulty)
    if not (difficulty and escalate) or run.passed or run.route_tier != "low":
        return run
    if run.failure_category == "infra_error":
        return run
    first = run
    run = _run_task_once(task, mode=mode, attempt=attempt, difficulty="mid")
    run.escalated = True
    run.metrics["first_attempt"] = {
        "route_tier": first.route_tier,
        "status": first.status,
        "failure_category": first.failure_category,
        "steps": first.metrics.get("steps"),
        "workdir": first.workdir,
        "route_cost_cny": first.metrics.get("route_cost_cny", 0.0),
    }
    for key in ("route_calls", "route_cloud_calls", "route_local_calls"):
        run.metrics[key] = int(run.metrics.get(key) or 0) + int(first.metrics.get(key) or 0)
    for key, ndigits in (("route_cost_cny", 6), ("route_latency_s", 2), ("elapsed_s", 1)):
        total = float(run.metrics.get(key) or 0) + float(first.metrics.get(key) or 0)
        run.metrics[key] = round(total, ndigits)
    return run


def _run_task_once(
    task: EngTask, *, mode: str, attempt: int, difficulty: str | None
) -> TaskRun:
    """单次作答（原 ``run_task`` 主体）：``difficulty`` 非空则 live 走路由并记录路由指标。"""
    if mode not in {"live", "ref", "noop"}:
        raise ValueError(f"unknown mode: {mode}")
    workdir = prepare_workdir(task)
    run = TaskRun(
        task_id=task.id,
        difficulty=task.difficulty,
        category=task.category,
        attempt=attempt,
        mode=mode,
        passed=False,
        workdir=str(workdir),
    )
    t0 = time.time()
    try:
        if mode == "live":
            if difficulty:
                from app.routing.tiers import parse_difficulty

                run.route_tier = parse_difficulty(difficulty)
            out = _run_agent(task, workdir, difficulty)
            run.status = str(out.get("status") or "")
            run.end_reason = str(out.get("end_reason") or "")
            run.answer = str(out.get("answer") or "")
            run.metrics = {"steps": int(out.get("steps") or 0), **extract_metrics(out.get("messages"))}
            if difficulty:
                run.metrics.update(route_metrics(out))
        elif mode == "ref":
            apply_reference(task, workdir)
            run.status = "completed"
            run.answer = task.reference_answer
        else:
            run.status = "completed"
    except Exception as exc:  # noqa: BLE001 — 单题异常不中断整套评测
        run.error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-800:]}"
    run.metrics["elapsed_s"] = round(time.time() - t0, 1)

    result: GradeResult = grade(task, workdir, run.answer)
    run.grade = result.to_dict()
    run.passed = result.passed and not run.error
    run.failure_category = classify_failure(run)
    return run
