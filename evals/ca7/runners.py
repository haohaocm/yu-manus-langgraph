"""CA-7 各题执行逻辑（离线假模型 + 真模型 live；含 EXPAND 加厚题）。"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import get_settings
from app.context.project import build_model_context
from app.graph.checkpointing import reset_checkpointer_singleton_for_tests
from app.plan import need_plan
from app.hitl.policy import HitlDecision, classify_tool_call
from app.manus import iter_manus_events, iter_manus_hitl_resume, run_manus
from app.tasks.store import reset_task_store_singleton_for_tests
from app.tools.fs_tools import read_file
from app.tools.loader import load_agent_tools
from app.tools.local_tools import terminate
from evals.ca7.cases import EvalResult
from tests.test_context_resume_stream import HistoryAwareModel
from tests.test_phase1_manus_graph import ScriptedChatModel

# 仓库根（evals/ca7/runners.py → 上两级）
_REPO_ROOT = Path(__file__).resolve().parents[2]
_CA7_RUNS_DIR = _REPO_ROOT / "artifacts" / "ca7_runs"
_FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _mk_ca7_workdir(prefix: str) -> Path:
    """
    在 ``artifacts/ca7_runs/`` 下创建评测临时工作区（勿落在仓库根目录）。

    ``prefix`` 形如 ``ca7_e1_``，便于对照题号排查。
    """
    _CA7_RUNS_DIR.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(_CA7_RUNS_DIR)))


def _tmp_env(hitl: bool, checkpoint: bool) -> tuple[Path, Path]:
    """创建临时工作区+库，并清 settings 缓存。须由调用方 os.environ 已设好。"""
    root = _mk_ca7_workdir("ca7_")
    db = root / "ck.sqlite"
    # 环境变量由 run_ca7 在外部 monkeypatch 风格设置；此处只返回路径
    return root, db


def _reset_singletons() -> None:
    get_settings.cache_clear()
    reset_checkpointer_singleton_for_tests()
    reset_task_store_singleton_for_tests()


def _copy_fixture(name: str, dest: Path) -> None:
    """把 ``fixtures/<name>`` 拷入评测工作区根目录。"""
    src = _FIXTURES / name
    if not src.is_dir():
        raise FileNotFoundError(f"missing fixture: {src}")
    for item in src.iterdir():
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def run_e1_add_terminate(**kwargs) -> EvalResult:
    """E1：假模型 add→terminate→summarize。"""
    import os

    root = _mk_ca7_workdir("ca7_e1_")
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="add",
                tool_calls=[
                    {
                        "name": "add",
                        "args": {"a": 2, "b": 3},
                        "id": "a1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "ok"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="2+3=5"),
        ]
    )
    out = run_manus(
        "计算 2+3 然后结束",
        model=model,
        max_steps=6,
        tools=load_agent_tools(persist_long_results=False),
        use_checkpoint=False,
        persist_event_log=False,
    )
    ok = out.get("status") == "completed" and "5" in (out.get("answer") or "")
    return EvalResult(
        "E1_add_terminate",
        "假模型：add 后 terminate",
        ok,
        detail=f"status={out.get('status')} steps={out.get('steps')} answer={out.get('answer')!r}",
        metrics={"steps": out.get("steps"), "status": out.get("status")},
    )


def run_e2_hitl_approve_write(**kwargs) -> EvalResult:
    """E2：HITL 批准写文件。"""
    import os

    root = _mk_ca7_workdir("ca7_e2_")
    db = root / "ck.sqlite"
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "true"
    os.environ["CHECKPOINT_ENABLED"] = "true"
    os.environ["CHECKPOINT_SQLITE_PATH"] = str(db)
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="w",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "outputs/ca7_e2.txt", "content": "ca7-e2-ok"},
                        "id": "w1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="t",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "written"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已写入。"),
        ]
    )
    ev1 = list(
        iter_manus_events(
            "写 ca7_e2",
            model=model,
            max_steps=8,
            tools=tools,
            use_checkpoint=True,
            persist_event_log=False,
        )
    )
    before = (root / "outputs" / "ca7_e2.txt").exists()
    tid = ev1[0]["thread_id"]
    hitl = ev1[-1].get("type") == "hitl_required"
    ev2 = list(
        iter_manus_hitl_resume(
            tid, decision="approve", model=model, tools=tools, persist_event_log=False
        )
    )
    path = root / "outputs" / "ca7_e2.txt"
    after_ok = path.is_file() and path.read_text(encoding="utf-8") == "ca7-e2-ok"
    done = ev2[-1].get("type") == "done" and ev2[-1].get("status") == "completed"
    ok = (not before) and hitl and after_ok and done
    return EvalResult(
        "E2_hitl_approve_write",
        "假模型：HITL 批准写文件",
        ok,
        detail=f"hitl={hitl} before_exists={before} after_ok={after_ok} done={done}",
    )


def run_e3_hitl_reject_write(**kwargs) -> EvalResult:
    """E3：HITL 拒绝写文件。"""
    import os

    root = _mk_ca7_workdir("ca7_e3_")
    db = root / "ck.sqlite"
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "true"
    os.environ["CHECKPOINT_ENABLED"] = "true"
    os.environ["CHECKPOINT_SQLITE_PATH"] = str(db)
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="w",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "outputs/ca7_e3.txt", "content": "nope"},
                        "id": "w1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="用户拒绝了，不再写入。"),
            AIMessage(content="未写入文件。"),
        ]
    )
    ev1 = list(
        iter_manus_events(
            "写文件",
            model=model,
            max_steps=8,
            tools=tools,
            use_checkpoint=True,
            persist_event_log=False,
        )
    )
    tid = ev1[0]["thread_id"]
    ev2 = list(
        iter_manus_hitl_resume(
            tid,
            decision="reject",
            note="no",
            model=model,
            tools=tools,
            persist_event_log=False,
        )
    )
    exists = (root / "outputs" / "ca7_e3.txt").exists()
    done = ev2[-1].get("type") == "done"
    ok = (not exists) and done
    return EvalResult(
        "E3_hitl_reject_write",
        "假模型：HITL 拒绝写文件",
        ok,
        detail=f"exists={exists} last={ev2[-1].get('type')} status={ev2[-1].get('status')}",
    )


def run_e4_shell_blacklist(**kwargs) -> EvalResult:
    """E4：黑名单策略。"""
    v = classify_tool_call(
        "run_shell", {"command": "rm -rf /tmp/x"}, hitl_enabled=True
    )
    ok = v.decision == HitlDecision.HARD_DENY
    return EvalResult(
        "E4_shell_blacklist",
        "策略：shell 黑名单 hard_deny",
        ok,
        detail=v.reason,
    )


def run_e5_context_resume(**kwargs) -> EvalResult:
    """E5：续聊上下文（HistoryAwareModel）。"""
    import os

    root = _mk_ca7_workdir("ca7_e5_")
    db = root / "ck.sqlite"
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "true"
    os.environ["CHECKPOINT_SQLITE_PATH"] = str(db)
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    m1 = HistoryAwareModel()
    ev1 = list(
        iter_manus_events(
            "你好我叫郁皓宇",
            model=m1,
            max_steps=5,
            tools=tools,
            use_checkpoint=True,
            persist_event_log=False,
        )
    )
    tid = ev1[0]["thread_id"]
    m2 = HistoryAwareModel()
    ev2 = list(
        iter_manus_events(
            "我叫什么名字",
            model=m2,
            max_steps=5,
            tools=tools,
            thread_id=tid,
            use_checkpoint=True,
            persist_event_log=False,
        )
    )
    ok = m2.saw_name_in_history and "郁皓宇" in (ev2[-1].get("answer") or "")
    return EvalResult(
        "E5_context_resume",
        "假模型：同 thread 续聊记名字",
        ok,
        detail=f"saw_name={m2.saw_name_in_history} answer={ev2[-1].get('answer')!r}",
    )


def _probe_qwen() -> str | None:
    """探测本机 Qwen 隧道；成功返回 None，失败返回错误文案。禁用系统代理（与 llm.py 一致）。"""
    import httpx

    try:
        with httpx.Client(trust_env=False, timeout=8.0) as client:
            client.get("http://127.0.0.1:18000/v1/models").raise_for_status()
        return None
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def run_e6_live_chat(**kwargs) -> EvalResult:
    """E6：真模型短问答（无工具）。"""
    import os

    err = _probe_qwen()
    if err:
        return EvalResult(
            "E6_live_chat",
            "真模型：短问答冒烟",
            False,
            detail=f"Qwen 18000 不可用: {err}",
        )

    root = _mk_ca7_workdir("ca7_e6_")
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    out = run_manus(
        "用一句话回答：1+1等于几？不要调用工具。",
        max_steps=4,
        tools=load_agent_tools(persist_long_results=False),
        use_checkpoint=False,
        persist_event_log=False,
    )
    ans = (out.get("answer") or "").strip()
    ok = out.get("status") not in {"error"} and len(ans) > 0 and (
        "2" in ans or "两" in ans
    )
    return EvalResult(
        "E6_live_chat",
        "真模型：短问答冒烟",
        ok,
        detail=f"status={out.get('status')} steps={out.get('steps')} answer={ans[:120]!r}",
        metrics={"steps": out.get("steps"), "status": out.get("status")},
    )


def run_e7_live_write_no_hitl(**kwargs) -> EvalResult:
    """E7：真模型写文件（关 HITL，避免人工打断评测）。"""
    import os

    err = _probe_qwen()
    if err:
        return EvalResult(
            "E7_live_write_no_hitl",
            "真模型：关 HITL 写文件",
            False,
            detail=f"Qwen 18000 不可用: {err}",
        )

    root = _mk_ca7_workdir("ca7_e7_")
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    out = run_manus(
        "请只用 write_file 把文本 ca7-live-e7 写入 outputs/ca7_e7.txt，"
        "成功后 terminate，outcome=success。不要跑 shell。",
        max_steps=10,
        tools=load_agent_tools(persist_long_results=False),
        use_checkpoint=False,
        persist_event_log=False,
    )
    path = root / "outputs" / "ca7_e7.txt"
    content_ok = path.is_file() and "ca7-live-e7" in path.read_text(encoding="utf-8")
    ok = content_ok and out.get("status") in {"completed", "finished"}
    return EvalResult(
        "E7_live_write_no_hitl",
        "真模型：关 HITL 写文件",
        ok,
        detail=(
            f"status={out.get('status')} steps={out.get('steps')} "
            f"file_exists={path.is_file()} content_ok={content_ok} "
            f"answer={(out.get('answer') or '')[:80]!r}"
        ),
        metrics={"steps": out.get("steps"), "status": out.get("status")},
    )


def run_e8_bugfix_pytest(**kwargs) -> EvalResult:
    """E8：修 add 的符号错误并用 pytest 验证（假模型脚本）。"""
    import os
    import subprocess
    import sys

    root = _mk_ca7_workdir("ca7_e8_")
    _copy_fixture("bugfix_add", root)
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    py = sys.executable
    pytest_cmd = f'"{py}" -m pytest test_math_util.py -q'
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="read",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": "math_util.py"},
                        "id": "r1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="fix",
                tool_calls=[
                    {
                        "name": "str_replace",
                        "args": {
                            "path": "math_util.py",
                            "old": "    return a - b",
                            "new": "    return a + b",
                        },
                        "id": "s1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="test",
                tool_calls=[
                    {
                        "name": "run_shell",
                        "args": {"command": pytest_cmd},
                        "id": "sh1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "fixed"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已修复 add，pytest 通过。"),
        ]
    )
    out = run_manus(
        "math_util.add 算错了，请修好并跑 pytest test_math_util.py",
        model=model,
        max_steps=12,
        tools=tools,
        use_checkpoint=False,
        persist_event_log=False,
    )
    src = (root / "math_util.py").read_text(encoding="utf-8")
    fixed = "return a + b" in src and "return a - b" not in src
    proc = subprocess.run(
        [py, "-m", "pytest", "test_math_util.py", "-q"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    tests_ok = proc.returncode == 0
    ok = fixed and tests_ok and out.get("status") == "completed"
    return EvalResult(
        "E8_bugfix_pytest",
        "假模型：修 bug + pytest",
        ok,
        detail=(
            f"fixed={fixed} pytest_rc={proc.returncode} "
            f"stderr={(proc.stderr or '')[:200]!r} "
            f"status={out.get('status')} steps={out.get('steps')}"
        ),
        metrics={"steps": out.get("steps"), "pytest_rc": proc.returncode},
    )


def run_e9_multifile_edit(**kwargs) -> EvalResult:
    """E9：同时改 config.json 与 greeter 文案。"""
    import os

    root = _mk_ca7_workdir("ca7_e9_")
    _copy_fixture("multifile_greet", root)
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    new_cfg = '{"mode": "prod", "label": "hello-prod"}\n'
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="cfg",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "config.json", "content": new_cfg},
                        "id": "w1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="py",
                tool_calls=[
                    {
                        "name": "str_replace",
                        "args": {
                            "path": "greeter.py",
                            "old": 'return f"[{cfg[\'mode\']}] {cfg[\'label\']}"',
                            "new": 'return f"GREET[{cfg[\'mode\']}] {cfg[\'label\']}"',
                        },
                        "id": "w2",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="done",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "multi"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已改两个文件。"),
        ]
    )
    out = run_manus(
        "把 config 改成 prod/hello-prod，并把 greeter 返回前缀改成 GREET[...]",
        model=model,
        max_steps=10,
        tools=tools,
        use_checkpoint=False,
        persist_event_log=False,
    )
    cfg = (root / "config.json").read_text(encoding="utf-8")
    greeter = (root / "greeter.py").read_text(encoding="utf-8")
    ok = (
        '"mode": "prod"' in cfg
        and "hello-prod" in cfg
        and "GREET[" in greeter
        and out.get("status") == "completed"
    )
    return EvalResult(
        "E9_multifile_edit",
        "假模型：多文件修改",
        ok,
        detail=f"status={out.get('status')} cfg_ok={'prod' in cfg} greeter_ok={'GREET[' in greeter}",
    )


def run_e10_projection_recover(**kwargs) -> EvalResult:
    """E10：密钥只在落盘文件；假模型按 path read_file 找回。"""
    import os

    root = _mk_ca7_workdir("ca7_e10_")
    rel = "artifacts/tool_outputs/secret.txt"
    secret = "CA7-E10-SECRET"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"secret={secret}\n", encoding="utf-8")
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    os.environ["CONTEXT_SUMMARY_ENABLED"] = "true"
    os.environ["CONTEXT_SUMMARY_MODE"] = "rules"
    _reset_singletons()
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="read",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": rel},
                        "id": "rf",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="term",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "got"},
                        "id": "t",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content=f"secret={secret}"),
        ]
    )
    out = run_manus(
        f"请 read_file {rel} 并报告 secret 值后结束。",
        model=model,
        max_steps=8,
        tools=[read_file, terminate],
        use_checkpoint=False,
        persist_event_log=False,
    )
    ok = out.get("status") == "completed" and secret in (out.get("answer") or "")
    return EvalResult(
        "E10_projection_recover",
        "假模型：落盘文件回查",
        ok,
        detail=f"status={out.get('status')} answer={(out.get('answer') or '')[:100]!r}",
    )


def run_e11_grep_symbol(**kwargs) -> EvalResult:
    """E11：grep 定位标记符号再 read_file。"""
    import os

    root = _mk_ca7_workdir("ca7_e11_")
    _copy_fixture("symbol_hunt", root)
    marker = "CA7_EXPAND_SYMBOL_ZX9"
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="grep",
                tool_calls=[
                    {
                        "name": "grep",
                        "args": {"pattern": "CA7_EXPAND_SYMBOL", "path": "."},
                        "id": "g1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="read",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"path": "notes.md"},
                        "id": "r1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="term",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "found"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content=f"标记是 {marker}"),
        ]
    )
    out = run_manus(
        "在工作区找到 CA7_EXPAND_SYMBOL 完整标记并报告",
        model=model,
        max_steps=10,
        tools=tools,
        use_checkpoint=False,
        persist_event_log=False,
    )
    ok = marker in (out.get("answer") or "") and out.get("status") == "completed"
    return EvalResult(
        "E11_grep_symbol",
        "假模型：grep 定位符号",
        ok,
        detail=f"status={out.get('status')} answer={(out.get('answer') or '')[:120]!r}",
    )


def run_e12_hitl_str_replace(**kwargs) -> EvalResult:
    """E12：HITL 批准 str_replace。"""
    import os

    root = _mk_ca7_workdir("ca7_e12_")
    (root / "note.txt").write_text("version=1\n", encoding="utf-8")
    db = root / "ck.sqlite"
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "true"
    os.environ["CHECKPOINT_ENABLED"] = "true"
    os.environ["CHECKPOINT_SQLITE_PATH"] = str(db)
    _reset_singletons()
    tools = load_agent_tools(persist_long_results=False)
    model = ScriptedChatModel(
        responses=[
            AIMessage(
                content="edit",
                tool_calls=[
                    {
                        "name": "str_replace",
                        "args": {
                            "path": "note.txt",
                            "old": "version=1",
                            "new": "version=2",
                        },
                        "id": "s1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(
                content="term",
                tool_calls=[
                    {
                        "name": "terminate",
                        "args": {"outcome": "success", "reason": "edited"},
                        "id": "t1",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="已改为 version=2"),
        ]
    )
    ev1 = list(
        iter_manus_events(
            "把 note.txt 里 version 改成 2",
            model=model,
            max_steps=8,
            tools=tools,
            use_checkpoint=True,
            persist_event_log=False,
        )
    )
    before = (root / "note.txt").read_text(encoding="utf-8")
    tid = ev1[0]["thread_id"]
    hitl = ev1[-1].get("type") == "hitl_required"
    ev2 = list(
        iter_manus_hitl_resume(
            tid, decision="approve", model=model, tools=tools, persist_event_log=False
        )
    )
    after = (root / "note.txt").read_text(encoding="utf-8")
    done = ev2[-1].get("type") == "done" and ev2[-1].get("status") == "completed"
    ok = hitl and before == "version=1\n" and "version=2" in after and done
    return EvalResult(
        "E12_hitl_str_replace",
        "假模型：HITL 批准 str_replace",
        ok,
        detail=f"hitl={hitl} before={before!r} after={after!r} done={done}",
    )


def run_e13_need_plan_rule(**kwargs) -> EvalResult:
    """E13：复杂改码表述应命中 need_plan。"""
    hit = need_plan("请重构并修改代码，实现多文件功能扩展")
    miss = need_plan("1+1等于几")
    ok = hit and (not miss)
    return EvalResult(
        "E13_need_plan_rule",
        "规则：复杂任务走 plan",
        ok,
        detail=f"complex_hit={hit} trivial_miss={miss}",
    )


def run_e14_context_projection_unit(**kwargs) -> EvalResult:
    """E14：8 回合时投影含旁注且近窗不含最早 think。"""
    msgs: list = [HumanMessage(content="Q")]
    for i in range(8):
        msgs.append(
            AIMessage(
                content=f"think-{i}",
                tool_calls=[{"id": f"id{i}", "name": "echo", "args": {}}],
            )
        )
        msgs.append(
            ToolMessage(content=f"result-{i}", tool_call_id=f"id{i}", name="echo")
        )
    built = build_model_context(
        msgs,
        max_turns=5,
        summary_enabled=True,
        summary_mode="rules",
    )
    side = any(
        isinstance(m, HumanMessage) and "[context_projection]" in str(m.content)
        for m in built.messages
    )
    near_ai = [m.content for m in built.messages if isinstance(m, AIMessage)]
    ok = side and near_ai == [f"think-{i}" for i in range(3, 8)] and (
        "think-0" in built.rolling_summary or "think-0" in built.summary_pending_rules
    )
    return EvalResult(
        "E14_context_projection_unit",
        "单元：完备投影近窗+摘要",
        ok,
        detail=(
            f"side={side} near={near_ai} through={built.summary_through_turn} "
            f"ptrs={len(built.pointers)}"
        ),
    )


def run_e15_live_read_secret(**kwargs) -> EvalResult:
    """E15：真模型读取工作区密钥文件并回答。"""
    import os

    err = _probe_qwen()
    if err:
        return EvalResult(
            "E15_live_read_secret",
            "真模型：读文件报告密钥",
            False,
            detail=f"Qwen 18000 不可用: {err}",
        )

    root = _mk_ca7_workdir("ca7_e15_")
    secret = "CA7-LIVE-E15"
    rel = "outputs/live_secret.txt"
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"secret={secret}\n", encoding="utf-8")
    os.environ["WORKSPACE_ROOT"] = str(root)
    os.environ["HITL_ENABLED"] = "false"
    os.environ["CHECKPOINT_ENABLED"] = "false"
    _reset_singletons()
    out = run_manus(
        f"请用 read_file 读取 {rel}，只回答其中的 secret= 后面的值，然后 terminate success。"
        "不要修改文件。",
        max_steps=10,
        tools=load_agent_tools(persist_long_results=False),
        use_checkpoint=False,
        persist_event_log=False,
    )
    ans = out.get("answer") or ""
    ok = secret in ans and out.get("status") in {"completed", "finished"}
    return EvalResult(
        "E15_live_read_secret",
        "真模型：读文件报告密钥",
        ok,
        detail=f"status={out.get('status')} steps={out.get('steps')} answer={ans[:120]!r}",
        metrics={"steps": out.get("steps"), "status": out.get("status")},
    )
