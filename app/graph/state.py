"""LangGraph 共享状态：在 reason / tools / summarize 节点之间传递。"""

from typing import Annotated, Literal, NotRequired, TypedDict

from langgraph.graph.message import add_messages


class ManusState(TypedDict):
    """一次 Manus 运行的图状态（对齐 Java BaseAgent 字段）。"""

    # 对话与工具消息；add_messages 表示节点返回的 messages 会追加而非整表覆盖
    messages: Annotated[list, add_messages]
    # 当前已执行的 reason 步数（从 1 递增）
    step: int
    # 最大步数，对应 Java maxStep
    max_steps: int
    # running：继续；其余为终态（见 app.graph.ending）
    # finished/error 为兼容旧值
    status: Literal[
        "running",
        "completed",
        "abandoned",
        "budget_exceeded",
        "cancelled",
        "finished",
        "error",
    ]
    # 人类可读轨迹（调试用），与面向用户的 final_answer 分离
    step_logs: list[str]
    # 总结器产出的最终用户答复
    final_answer: str
    # 结束原因（成功说明 / 放弃原因 / 超步说明等）
    end_reason: str
    # 规划：跳过时 plan 为空且 plan_skipped=True
    plan: list[str]
    plan_skipped: bool
    # 硬进度 cursor（0-based）；等于 len(plan) 表示全部完成；由 tools 出口推进（步骤 B）
    plan_step_index: int
    # 与 plan 等长的步状态：pending|in_progress|done|failed|skipped
    plan_status: NotRequired[list[str]]
    # 计划版本（首版 1；每次重规划 +1）
    plan_version: NotRequired[int]
    # 已执行重规划次数（用于上限）
    replan_count: NotRequired[int]
    # 最近阻塞/重规划原因短说明
    plan_blockers: NotRequired[str]
    # 当前计划步连续评价失败次数（达上限后标 failed）
    step_retry_count: NotRequired[int]
    # 最近一次评价：passed/reason/rule/step_index/...
    last_eval: NotRequired[dict]
    # 与 plan 等长的可选验收条件列表（缺省按工具类型推断）
    plan_acceptance: NotRequired[list]
    # 任务级门禁最近一次结果
    last_task_verify: NotRequired[dict]
    # HITL-DYN：同线程连续「人拒绝工具」次数（批准成功或 replan 后清零）
    hitl_reject_count: NotRequired[int]
    # PLAN-CLF：入口分流结论（供路由与日志）
    plan_clf_need: NotRequired[bool]
    plan_clf_reason: NotRequired[str]
    plan_clf_source: NotRequired[str]
    plan_clf_confidence: NotRequired[str]
    # 可选关键产物：[{path, text?}, ...]
    plan_verify_files: NotRequired[list]
    # 滚动摘要；已吸收最大 turn.index（-1=尚未）；待 LLM 压缩的规则事实
    rolling_summary: NotRequired[str]
    summary_through_turn: NotRequired[int]
    summary_pending_rules: NotRequired[str]
    summary_pending_turn_count: NotRequired[int]
