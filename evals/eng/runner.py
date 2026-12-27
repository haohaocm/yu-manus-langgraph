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
from evals.eng.grader import (
    FrozenPatch,
    GradeResult,
    freeze_patch,
    grade,
    grade_in_isolated_copy,
)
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


@dataclass(frozen=True)
class VisibleTaskInput:
    """
    S0-T5 ``production`` 模式下决策阶段唯一可见的输入。

    刻意剔除 ``difficulty``、``hidden_tests``、``reference``、``mutants`` 与所有判分规则，
    在类型层面阻断标签或隐藏答案泄露给运行期模型与路由器。
    """

    task_id: str
    prompt: str
    repo_dir: Path
    max_steps: int


def visible_task_input(task: EngTask) -> VisibleTaskInput:
    """从完整 ``EngTask`` 抽取运行期可见输入，剥离难度标签与全部隐藏评分信息。"""
    return VisibleTaskInput(
        task_id=task.id,
        prompt=task.prompt,
        repo_dir=task.repo_dir,
        max_steps=task.max_steps,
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
    # S0-T5 EVAL-SPLIT：显式记录评测协议、难度标签来源、重试来源、冻结补丁摘要与工具顺序
    eval_protocol: str = "single"
    difficulty_source: str = "none"
    retry_source: str = "none"
    patch_digest: str = ""
    tool_sequence: list[str] = field(default_factory=list)
    # S0-T4 衔接：保留运行期自身验证状态，与隐藏评分分开查询
    verification: str = ""
    verification_reason: str = ""
    # S0-T6 METRICS：统一指标字段（首次/最终结果、模型版本、重试、费用、GPU秒、延迟、故障分类）
    first_passed: bool | None = None
    model_version: str = ""
    retries: int = 0
    cost_cny: float = 0.0
    gpu_seconds: float = 0.0
    latency_s: float = 0.0
    outcome_kind: str = ""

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
    MULTI-AGENT-ROUTE + S0-T6 METRICS：从 ``run_manus`` 结果的 ``call_records`` 汇总分级调用指标——
    云端（凡非 ``local`` 档案）/ 本地调用次数、纯模型耗时、本地 GPU 秒、去重模型版本与实计花费。
    """
    records = out.get("call_records") or []
    models: list[str] = []
    for r in records:
        m = str(r.get("model") or "").strip()
        if m:
            short = m.rsplit("/", 1)[-1]
            if short not in models:
                models.append(short)
    gpu_sec = sum(float(r.get("latency_s") or 0) for r in records if r.get("profile") == "local")
    return {
        "route_calls": len(records),
        "route_cloud_calls": sum(1 for r in records if r.get("profile") != "local"),
        "route_local_calls": sum(1 for r in records if r.get("profile") == "local"),
        "route_latency_s": round(sum(float(r.get("latency_s") or 0) for r in records), 2),
        "route_gpu_seconds": round(gpu_sec, 3),
        "route_cost_cny": round(sum(float(r.get("cost_cny") or 0) for r in records), 6),
        "route_models": models,
    }


def classify_outcome_kind(run: TaskRun) -> str:
    """
    S0-T6 区分三类运行结局：

    - ``"passed"``：隐藏评分通过且无报错；
    - ``"infra_failure"``：连不上模型服务、额度耗尽/鉴权失败等基础设施故障；
    - ``"task_failure"``：测试未过、禁改文件、步数上限、未正常结束或单题代码异常等任务失败。
    """
    if run.passed:
        return "passed"
    if run.failure_category == "infra_error" or is_infra_error(run.error):
        return "infra_failure"
    return "task_failure"


def _merge_model_versions(*parts: str) -> str:
    """把多次尝试的模型版本按首次出现去重拼接（空串自动忽略）。"""
    seen: list[str] = []
    for part in parts:
        for token in (part or "").split("+"):
            t = token.strip()
            if t and t not in seen:
                seen.append(t)
    return "+".join(seen)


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


def extract_tool_sequence(messages: list | None) -> list[str]:
    """按执行顺序提取 ``AIMessage.tool_calls`` 中的工具名称列表，用于回放不变性检验。"""
    from langchain_core.messages import AIMessage

    seq: list[str] = []
    for m in messages or []:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls or []:
                seq.append(str(tc.get("name") or "?"))
    return seq


def prepare_workdir(task: EngTask) -> Path:
    """在 ``artifacts/eval_eng_runs/`` 下新建临时目录并拷入初始仓库。"""
    return prepare_workdir_from_repo(task.id, task.repo_dir)


def prepare_workdir_from_repo(task_id: str, repo_dir: Path) -> Path:
    """仅根据题目 id 与可见初始仓库目录创建临时工作区。"""
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix=f"{task_id}_", dir=str(RUNS_DIR)))
    shutil.copytree(repo_dir, workdir, dirs_exist_ok=True)
    return workdir


def apply_reference(task: EngTask, workdir: Path) -> None:
    """把 ``reference/`` 下的文件覆盖到工作区（模拟一次完美作答）。"""
    if task.reference_dir.is_dir():
        shutil.copytree(task.reference_dir, workdir, dirs_exist_ok=True)


@contextmanager
def eval_environment(
    workdir: Path,
    *,
    extra_env: dict[str, str] | None = None,
) -> Iterator[None]:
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
        **(extra_env or {}),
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
    在评测环境里跑一次真模型 Agent，返回 ``run_manus`` 的结果字典（供 ``single`` 与 ``oracle`` 兼容模式使用）。

    ``difficulty`` 非空时开启多模型路由（按传入难度标签分模型调用）；为空走单模型旧逻辑。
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


def _run_production_agent(
    visible: VisibleTaskInput,
    workdir: Path,
    *,
    model: Any | None = None,
    route_invoker: Any | None = None,
    tools: list | None = None,
) -> dict[str, Any]:
    """
    S0-T5 ``production`` 实际入口执行器：只接收 ``VisibleTaskInput`` 与可见工作区。

    开启 ``LLM_ROUTING_ENABLED=true`` 并传 ``difficulty=None``，由系统自行按用户任务判档，
    不接触题库难度标签、隐藏测试或参考答案。
    """
    from app.manus import run_manus
    from app.tools.loader import load_agent_tools

    with eval_environment(workdir, extra_env={"LLM_ROUTING_ENABLED": "true"}):
        loaded_tools = tools if tools is not None else load_agent_tools(persist_long_results=False)
        return run_manus(
            visible.prompt + _PROMPT_SUFFIX,
            max_steps=visible.max_steps,
            model=model,
            tools=loaded_tools,
            use_checkpoint=False,
            persist_event_log=False,
            difficulty=None,
            route_invoker=route_invoker,
        )


def _resolve_eval_protocol(
    *,
    mode: str,
    route: bool,
    production: bool,
    eval_mode: str | None,
) -> str:
    """规范化本次运行的评测协议：``production`` / ``oracle`` / ``single`` / ``ref`` / ``noop``。"""
    if mode != "live":
        return mode
    if eval_mode is not None:
        normalized = eval_mode.strip().lower()
        if normalized not in {"production", "oracle", "single"}:
            raise ValueError(f"unknown eval_mode: {eval_mode!r}")
        if production and normalized != "production":
            raise ValueError("production=True conflicts with eval_mode")
        if route and normalized == "production":
            raise ValueError("route=True (oracle) cannot be combined with production mode")
        return normalized
    if production and route:
        raise ValueError("route=True (oracle) cannot be combined with production=True")
    if production:
        return "production"
    if route:
        return "oracle"
    return "single"


def run_task(
    task: EngTask,
    *,
    mode: str = "live",
    attempt: int = 1,
    route: bool = False,
    escalate: bool = True,
    production: bool = False,
    eval_mode: str | None = None,
    model: Any | None = None,
    route_invoker: Any | None = None,
    tools: list | None = None,
) -> TaskRun:
    """
    跑一道题一次：准备工作区 → 按协议作答 → 冻结补丁 → 独立判分 → 归类失败。

    S0-T5 分离三种 live 协议：
    - ``production``（实际入口）：只传 ``VisibleTaskInput`` 与可见仓库，由系统自动判档；
      先冻结补丁（``freeze_patch``）再在独立副本判分；**严格禁用评分驱动的线上重试**。
    - ``oracle``（旧 ``--route`` 已知难度对照）：按题目 ``difficulty`` 分级调用模型；
      ``escalate=True`` 时 low 档隐藏评分失败会在新工作区用 mid 档重跑一次，并显式标注
      ``difficulty_source="oracle_task_label"`` 与 ``retry_source="grader_low_to_mid"``。
    - ``single``（旧单模型）：不传难度、不触发评分驱动重跑。
    """
    protocol = _resolve_eval_protocol(
        mode=mode, route=route, production=production, eval_mode=eval_mode
    )
    if protocol == "production":
        return _run_production_once(
            task,
            attempt=attempt,
            model=model,
            route_invoker=route_invoker,
            tools=tools,
        )

    difficulty = task.difficulty if protocol == "oracle" else None
    diff_source = "oracle_task_label" if protocol == "oracle" else "none"
    retry_source = "grader_low_to_mid" if (protocol == "oracle" and escalate) else "none"

    run = _run_task_once(
        task,
        mode=mode,
        attempt=attempt,
        difficulty=difficulty,
        eval_protocol=protocol,
        difficulty_source=diff_source,
        retry_source=retry_source,
    )
    if not (protocol == "oracle" and escalate) or run.passed or run.route_tier != "low":
        return run
    if run.failure_category == "infra_error":
        return run
    first = run
    run = _run_task_once(
        task,
        mode=mode,
        attempt=attempt,
        difficulty="mid",
        eval_protocol=protocol,
        difficulty_source=diff_source,
        retry_source="grader_low_to_mid",
    )
    run.escalated = True
    run.first_passed = bool(first.passed)
    run.retries = int(first.retries or 0) + 1
    run.model_version = _merge_model_versions(first.model_version, run.model_version)
    run.metrics["first_attempt"] = {
        "route_tier": first.route_tier,
        "status": first.status,
        "passed": first.passed,
        "failure_category": first.failure_category,
        "outcome_kind": first.outcome_kind,
        "steps": first.metrics.get("steps"),
        "workdir": first.workdir,
        "route_cost_cny": first.metrics.get("route_cost_cny", 0.0),
        "route_gpu_seconds": first.metrics.get("route_gpu_seconds", 0.0),
        "patch_digest": first.patch_digest,
    }
    for key in ("route_calls", "route_cloud_calls", "route_local_calls"):
        run.metrics[key] = int(run.metrics.get(key) or 0) + int(first.metrics.get(key) or 0)
    for key, ndigits in (
        ("route_cost_cny", 6),
        ("route_latency_s", 2),
        ("route_gpu_seconds", 3),
        ("elapsed_s", 1),
    ):
        total = float(run.metrics.get(key) or 0) + float(first.metrics.get(key) or 0)
        run.metrics[key] = round(total, ndigits)
    run.cost_cny = round(float(first.cost_cny or 0) + float(run.cost_cny or 0), 6)
    run.gpu_seconds = round(float(first.gpu_seconds or 0) + float(run.gpu_seconds or 0), 3)
    run.latency_s = round(float(first.latency_s or 0) + float(run.latency_s or 0), 2)
    run.outcome_kind = classify_outcome_kind(run)
    return run


def _run_production_once(
    task: EngTask,
    *,
    attempt: int,
    model: Any | None = None,
    route_invoker: Any | None = None,
    tools: list | None = None,
) -> TaskRun:
    """
    S0-T5 实际入口单次执行：
    1. 仅抽取 ``VisibleTaskInput``，准备可见工作区并运行 Agent（不传难度、不看隐藏规则）；
    2. 在判分前调用 ``freeze_patch`` 冻结补丁与 ``patch_digest``；
    3. 在独立工作区副本上调用 ``grade_in_isolated_copy`` 完成隐藏评分，绝不按评分重跑。
    """
    visible = visible_task_input(task)
    workdir = prepare_workdir_from_repo(visible.task_id, visible.repo_dir)
    run = TaskRun(
        task_id=task.id,
        difficulty=task.difficulty,
        category=task.category,
        attempt=attempt,
        mode="live",
        passed=False,
        workdir=str(workdir),
        eval_protocol="production",
        difficulty_source="auto",
        retry_source="none",
    )
    t0 = time.time()
    try:
        out = _run_production_agent(
            visible,
            workdir,
            model=model,
            route_invoker=route_invoker,
            tools=tools,
        )
        run.status = str(out.get("status") or "")
        run.end_reason = str(out.get("end_reason") or "")
        run.verification = str(out.get("verification") or "")
        run.verification_reason = str(out.get("verification_reason") or "")
        run.answer = str(out.get("answer") or "")
        run.route_tier = str(out.get("route_tier") or "")
        msgs = out.get("messages") or []
        run.tool_sequence = extract_tool_sequence(msgs)
        run.metrics = {"steps": int(out.get("steps") or 0), **extract_metrics(msgs)}
        run.metrics.update(route_metrics(out))
        if out.get("route_source"):
            run.metrics["route_source"] = str(out.get("route_source"))
    except Exception as exc:  # noqa: BLE001 — 单题异常不中断整套评测
        run.error = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-800:]}"
    run.metrics["elapsed_s"] = round(time.time() - t0, 1)

    # 先冻结补丁（此时尚未接触任何隐藏测试或评分逻辑）
    frozen: FrozenPatch = freeze_patch(visible.repo_dir, workdir)
    run.patch_digest = frozen.patch_digest
    run.metrics["patch_digest"] = frozen.patch_digest
    run.metrics["frozen_changed_files"] = list(frozen.changed_files)

    # 再在独立副本上执行隐藏评分，不污染 Agent 原工作区，且不按评分触发重试
    result: GradeResult = grade_in_isolated_copy(task, workdir, run.answer)
    run.grade = result.to_dict()
    run.passed = result.passed and not run.error
    run.first_passed = run.passed
    run.retries = 0
    run.failure_category = classify_failure(run)
    run.outcome_kind = classify_outcome_kind(run)
    run.latency_s = float(run.metrics.get("elapsed_s") or 0.0)
    run.cost_cny = float(run.metrics.get("route_cost_cny") or 0.0)
    run.gpu_seconds = float(run.metrics.get("route_gpu_seconds") or 0.0)
    run.model_version = _merge_model_versions(*list(run.metrics.get("route_models") or []))
    return run


def _run_task_once(
    task: EngTask,
    *,
    mode: str,
    attempt: int,
    difficulty: str | None,
    eval_protocol: str = "single",
    difficulty_source: str = "none",
    retry_source: str = "none",
) -> TaskRun:
    """单次作答（``single`` / ``oracle`` / ``ref`` / ``noop``）：运行后先冻结补丁再独立判分。"""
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
        eval_protocol=eval_protocol,
        difficulty_source=difficulty_source,
        retry_source=retry_source,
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
            run.verification = str(out.get("verification") or "")
            run.verification_reason = str(out.get("verification_reason") or "")
            run.answer = str(out.get("answer") or "")
            msgs = out.get("messages") or []
            run.tool_sequence = extract_tool_sequence(msgs)
            run.metrics = {"steps": int(out.get("steps") or 0), **extract_metrics(msgs)}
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

    frozen = freeze_patch(task.repo_dir, workdir)
    run.patch_digest = frozen.patch_digest
    run.metrics["patch_digest"] = frozen.patch_digest
    run.metrics["frozen_changed_files"] = list(frozen.changed_files)

    result: GradeResult = grade(task, workdir, run.answer)
    run.grade = result.to_dict()
    run.passed = result.passed and not run.error
    run.first_passed = run.passed
    run.retries = 0
    run.failure_category = classify_failure(run)
    run.outcome_kind = classify_outcome_kind(run)
    run.latency_s = float(run.metrics.get("elapsed_s") or 0.0)
    run.cost_cny = float(run.metrics.get("route_cost_cny") or 0.0)
    run.gpu_seconds = float(run.metrics.get("route_gpu_seconds") or 0.0)
    run.model_version = _merge_model_versions(*list(run.metrics.get("route_models") or []))
    return run
