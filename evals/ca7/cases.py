"""
CA-7 固定题定义（含 EXPAND 加厚题）。

每题：id / 标题 / 模式（offline|live）/ 说明 / 运行函数名。
离线题用假模型，可重复；live 题打真 Qwen（需 18000）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class EvalResult:
    """单题结果。"""

    case_id: str
    title: str
    passed: bool
    detail: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvalCase:
    """固定题元数据。"""

    id: str
    title: str
    mode: str  # offline | live
    description: str
    run: Callable[..., EvalResult]


def get_cases() -> list[EvalCase]:
    """返回全部 CA-7 题（延迟导入 runner，避免环依赖）。"""
    from evals.ca7 import runners

    return [
        EvalCase(
            id="E1_add_terminate",
            title="假模型：add 后 terminate",
            mode="offline",
            description="2+3=5，status=completed，步数合理",
            run=runners.run_e1_add_terminate,
        ),
        EvalCase(
            id="E2_hitl_approve_write",
            title="假模型：HITL 批准写文件",
            mode="offline",
            description="未批不落盘；approve 后 outputs/ca7_e2.txt 内容正确",
            run=runners.run_e2_hitl_approve_write,
        ),
        EvalCase(
            id="E3_hitl_reject_write",
            title="假模型：HITL 拒绝写文件",
            mode="offline",
            description="reject 后文件不存在，图仍能 done",
            run=runners.run_e3_hitl_reject_write,
        ),
        EvalCase(
            id="E4_shell_blacklist",
            title="策略：shell 黑名单 hard_deny",
            mode="offline",
            description="rm -rf 类命令硬拒",
            run=runners.run_e4_shell_blacklist,
        ),
        EvalCase(
            id="E5_context_resume",
            title="假模型：同 thread 续聊记名字",
            mode="offline",
            description="先自我介绍再问名字，历史可见",
            run=runners.run_e5_context_resume,
        ),
        EvalCase(
            id="E8_bugfix_pytest",
            title="假模型：修 bug + pytest",
            mode="offline",
            description="修好 math_util.add 且 pytest 通过",
            run=runners.run_e8_bugfix_pytest,
        ),
        EvalCase(
            id="E9_multifile_edit",
            title="假模型：多文件修改",
            mode="offline",
            description="config.json + greeter.py 均改对",
            run=runners.run_e9_multifile_edit,
        ),
        EvalCase(
            id="E10_projection_recover",
            title="假模型：落盘文件回查",
            mode="offline",
            description="read_file 找回 secret",
            run=runners.run_e10_projection_recover,
        ),
        EvalCase(
            id="E11_grep_symbol",
            title="假模型：grep 定位符号",
            mode="offline",
            description="grep+read 找到 CA7_EXPAND_SYMBOL_ZX9",
            run=runners.run_e11_grep_symbol,
        ),
        EvalCase(
            id="E12_hitl_str_replace",
            title="假模型：HITL 批准 str_replace",
            mode="offline",
            description="批准后 note.txt version=2",
            run=runners.run_e12_hitl_str_replace,
        ),
        EvalCase(
            id="E13_need_plan_rule",
            title="规则：复杂任务走 plan",
            mode="offline",
            description="need_plan 复杂命中、简单不命中",
            run=runners.run_e13_need_plan_rule,
        ),
        EvalCase(
            id="E14_context_projection_unit",
            title="单元：完备投影近窗+摘要",
            mode="offline",
            description="8 回合时旁注+近窗正确",
            run=runners.run_e14_context_projection_unit,
        ),
        EvalCase(
            id="E6_live_chat",
            title="真模型：短问答冒烟",
            mode="live",
            description="不问工具；status 非 error；有非空 answer",
            run=runners.run_e6_live_chat,
        ),
        EvalCase(
            id="E7_live_write_no_hitl",
            title="真模型：关 HITL 写文件",
            mode="live",
            description="HITL_ENABLED=false；写出 outputs/ca7_e7.txt",
            run=runners.run_e7_live_write_no_hitl,
        ),
        EvalCase(
            id="E15_live_read_secret",
            title="真模型：读文件报告密钥",
            mode="live",
            description="read_file 读出 CA7-LIVE-E15",
            run=runners.run_e15_live_read_secret,
        ),
    ]
