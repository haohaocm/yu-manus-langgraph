"""LangGraph 共享状态：在 reason / tools / summarize 节点之间传递。"""

from typing import Annotated, Literal, NotRequired, TypedDict

from langgraph.graph.message import add_messages


class ManusState(TypedDict):
    """
    一次 Manus 运行的图状态（对齐 Java BaseAgent 字段）。

    MEM-LAYERS：短期字段见 ``app.context.memory_layers.SHORT_TERM_KEYS``；
    ``messages`` 为完整账本；``suppressed_run_ids`` / 滚动摘要属会话侧。
    """

    # —— 完整账本（过程可 append；结束晋升后进入会话表面）——
    # 对话与工具消息；add_messages 表示节点返回的 messages 会追加而非整表覆盖
    messages: Annotated[list, add_messages]
    # 最大步数，对应 Java maxStep（会话/配置级，开跑写入）
    max_steps: int

    # —— 短期记忆（本轮 run；开跑/续聊由 short_term_reset_values 重置）——
    # 当前已执行的 reason 步数（从 1 递增）
    step: int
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
    # S0-T4 VERIFY-STATE：统一验证结论（verified / failed / unverified / not_required）及原因
    verification: NotRequired[str]
    verification_reason: NotRequired[str]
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
    # 改代码类收尾证据门禁本轮已拦截次数（达到上限后放行并标注未通过自检）
    edit_gate_blocks: NotRequired[int]
    # STEP-STOP T1：AI 完成裁判本轮已挡回收尾的次数
    completion_judge_blocks: NotRequired[int]
    # ROUTE-SSE：本轮多模型路由的任务档位（low/mid/high）；空串表示未开路由（单一模型）
    route_tier: NotRequired[str]
    # SUBAGENT-EXP：最近一次 explore_codebase 报告（摘要/路径等）
    explore_last_report: NotRequired[dict]
    # QUERY-REWRITE：整理后的有效任务文本与元数据（供 plan_clf/plan）
    query_rewrite_text: NotRequired[str]
    query_rewrite_need_clarify: NotRequired[bool]
    query_rewrite_clarify_question: NotRequired[str]
    query_rewrite_source: NotRequired[str]
    query_rewrite_reason: NotRequired[str]
    query_rewrite_confidence: NotRequired[str]
    # PLAN-CLF：入口分流结论（供路由与日志）
    plan_clf_need: NotRequired[bool]
    plan_clf_reason: NotRequired[str]
    plan_clf_source: NotRequired[str]
    plan_clf_confidence: NotRequired[str]
    # REASON-TASK T0：任务类型（qa/edit/explore/general；与 need_plan 正交）
    task_type: NotRequired[str]
    task_type_reason: NotRequired[str]
    task_type_source: NotRequired[str]
    # 可选关键产物：[{path, text?}, ...]
    plan_verify_files: NotRequired[list]
    # 本轮开跑身份（INGRESS 写入；persist_run 落盘用）
    run_id: NotRequired[str]
    # S2-T0 IMG-CONTRACT：本轮有序图片附件轻引用（绝不含原图字节或 Base64）
    attachment_refs: NotRequired[list[dict]]
    # 图内 persist_run 是否已落盘（防 manus 成功路径双写）
    persist_run_done: NotRequired[bool]

    # —— 会话侧（跨轮；续聊不重置）——
    # HITL-DYN：同线程连续「人拒绝工具」次数（批准成功或 replan 后清零）
    hitl_reject_count: NotRequired[int]
    # 滚动摘要；已吸收最大 turn.index（-1=尚未）；待 LLM 压缩的规则事实
    rolling_summary: NotRequired[str]
    summary_through_turn: NotRequired[int]
    summary_pending_rules: NotRequired[str]
    summary_pending_turn_count: NotRequired[int]
    # ATTEMPT-HIST：对表面历史隐藏的 run_id 列表（取消收尾写入；总历史仍保留）
    suppressed_run_ids: NotRequired[list[str]]
    # MEM-LAYERS：已晋升进会话表面的 run_id 列表（正常结束写入；续聊保留）
    committed_run_ids: NotRequired[list[str]]
    # CRED-SCORE：本轮检索等证据的可信度旁路（工具后处理追加）
    evidence_creds: NotRequired[list]
    # ERR-1：本轮工具契约失败摘要（tools 后处理覆盖写入）
    last_tool_errors: NotRequired[list]
    # LONG-MEM-NEST N2：长期记忆焦点目录（相对 WORKSPACE_ROOT；工具成功后更新）
    long_mem_focus_dir: NotRequired[str]
