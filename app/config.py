"""应用配置：从环境变量 / .env 加载（pydantic-settings）。"""

from dataclasses import dataclass
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class ModelProfile:
    """单个模型的连接、推理与视觉能力配置档案（不可变，供工厂与路由按名取用）。"""

    name: str
    base_url: str
    api_key: str
    model_name: str
    enable_thinking: bool | None = None
    context_window: int = 0
    max_output_tokens: int = 0
    # 思考开关的请求字段风格：bailian=extra_body.enable_thinking；deepseek=extra_body.thinking.type
    thinking_style: str = "bailian"
    # S2-T4 IMG-ROUTE：视觉能力、支持格式、单次最大图数、单图价格与供应商展示名
    supports_vision: bool = False
    supported_image_formats: tuple[str, ...] = ()
    max_images_per_request: int = 0
    image_price_per_image_cny: float | None = None
    vendor_label: str = ""


class Settings(BaseSettings):
    """与 .env.example 字段对应；改配置后需 clear get_settings 缓存。"""

    # .env.local（gitignore）后加载、覆盖 .env：放云端 Key 等本机私有项；进程环境变量优先级最高
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # CLOUD-MODEL：当前默认模型档案（cloud=阿里云百炼，local=实验室 vLLM）
    llm_profile: str = "cloud"

    # OpenAI 兼容端点（cloud 档案默认读这组字段，向后兼容现有 .env / .env.local）
    openai_base_url: str = "https://ws-si6iusd64o5tx01d.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    openai_api_key: str = "EMPTY"
    model_name: str = "qwen4-35b-a3b"
    # CLOUD-QWEN：百炼深度思考开关，经 extra_body.enable_thinking 传；None=不传（服务端默认，vLLM 不认该字段）
    llm_enable_thinking: bool | None = None
    # CTX-8K-DYN：cloud 档案（百炼 qwen4-35b-a3b，1M 上下文）窗口；MODEL_CONTEXT_WINDOW>0 时以其为准（兼容旧配置）
    cloud_context_window: int = 1_000_000

    # CLOUD-MODEL：local 档案（实验室 vLLM，经本机 18000 隧道；不传 enable_thinking）
    local_openai_base_url: str = "http://127.0.0.1:18000/v1"
    local_openai_api_key: str = "EMPTY"
    local_model_name: str = "/home/data/data_taihy/Qwen2.5-32B-AWQ"
    # 须与服务器 start_qwen_vllm.sh 的 --max-model-len 一致（12-23 由 8192 扩到 16384）
    local_context_window: int = 16384
    local_max_output_tokens: int = 0

    # DEEPSEEK-MODEL：deepseek（V4.1-Flash）/ deepseek_pro（V4-Pro）档案；Key 放 .env.local 的 DEEPSEEK_API_KEY
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_api_key: str = "EMPTY"
    deepseek_model_name: str = "deepseek-flash"
    deepseek_pro_model_name: str = "deepseek-v4-pro"
    # 服务端默认开思考；False=发 thinking.type=disabled（思考 + 多轮工具调用需回传 reasoning_content，LangChain 会丢）
    deepseek_enable_thinking: bool | None = False
    # 12-20 探测 deepseek-flash / deepseek-v4-pro 均为 1M 上下文
    deepseek_context_window: int = 1_000_000
    deepseek_max_output_tokens: int = 0

    # MULTI-AGENT-ROUTE：难度档位 → 模型档案（cloud / local / deepseek / deepseek_pro），可在 .env 覆盖
    llm_tier_low: str = "local"
    llm_tier_mid: str = "deepseek"
    llm_tier_high: str = "deepseek"
    # 路由总开关：false 时 run_manus 完全走旧逻辑（单一模型）；显式传 difficulty 也会开启路由
    llm_routing_enabled: bool = False
    # 未传 difficulty 时的默认任务难度
    llm_default_tier: str = "mid"
    max_steps: int = 10

    # MCP 网关；enabled=false 时用本地 add/echo 做离线演示
    mcp_gateway_url: str = "http://127.0.0.1:8090/mcp"
    mcp_enabled: bool = False
    mcp_caller_id: str = "yu-manus-langgraph"
    # MCP-PAR：mcp_call_many 连续只读调用并发（写调用作分隔点按原顺序执行）
    mcp_par_enabled: bool = True
    mcp_par_max_workers: int = 4

    api_host: str = "127.0.0.1"
    api_port: int = 8200

    # INT-1：网关→本服务共享密钥。空=不校验（本地试玩默认）；非空则仅 /agent/* 要求
    # 请求头：X-Manus-Key 或 Authorization: Bearer <key>
    ingress_api_key: str = ""

    # CE-2.1：Agent 可读写沙箱根。默认 artifacts/agent_workspace（勿用仓库根，避免作文等落到源码旁）

    # 相对路径相对仓库根解析；要改真实工程时设 WORKSPACE_ROOT=目标路径
    workspace_root: str = "artifacts/agent_workspace"

    # FS-SCOPE：true=只读路径可出工作根（仍拒敏感黑名单）；false=读也锁工作根
    fs_scope_read_enabled: bool = True
    # 追加黑名单（逗号分隔）；空=只用内置默认
    fs_scope_read_deny_dirs: str = ""
    fs_scope_read_deny_names: str = ""
    fs_scope_read_deny_suffixes: str = ""
    fs_scope_read_deny_prefixes: str = ""

    # CA-1：写文件安全阀（S1 纯函数；S2 再挂工具）
    max_write_bytes: int = 512_000  # UTF-8 编码后上限
    write_backup: bool = True  # 覆盖前写 *.ca1.bak
    # 写 .py 前用 ast.parse 检查；新内容有语法错误则拒写（原文件不变）并回喂行号
    write_py_syntax_check: bool = True
    # write_file 覆盖已有 .py 时，若删掉了原有顶层函数/类则拒写
    write_guard_removed_defs: bool = True

    # CA-2：受控 shell
    shell_timeout_sec: float = 60.0
    shell_max_output_chars: int = 80_000
    # S1-T2 EXEC-API：命令执行后端（local / isolated）与附加环境变量白名单（逗号分隔）
    execution_backend: str = "local"
    execution_env_allowlist: str = ""
    # S1-T3 SANDBOX：非特权临时容器隔离配置（默认断网、只读根、资源受限、非 root）
    sandbox_docker_binary: str = "docker"
    sandbox_image: str = "yu-manus-sandbox:latest"
    sandbox_network_mode: str = "none"
    sandbox_cpus: float = 1.0
    sandbox_memory_mb: int = 512
    sandbox_pids_limit: int = 128
    sandbox_user: str = "65532:65532"
    sandbox_read_only_rootfs: bool = True
    sandbox_tmpfs_mb: int = 64

    # CA-4：LangGraph SQLite checkpointer（相对仓库根或绝对路径）
    checkpoint_sqlite_path: str = "artifacts/checkpoints/manus.sqlite"
    checkpoint_enabled: bool = True

    # CA-6 HITL：总开关。false 时 policy 全部 allow_auto（S3 接闸后才真正改执行路径）
    hitl_enabled: bool = True
    # 工作根内 write_file/str_replace 信任免批（true=默认信任 WORKSPACE_ROOT 内写入）
    # 路径出逃仍 need_approve；执行层沙箱仍可能拒绝根外写出
    hitl_trust_workspace_writes: bool = True
    # 工作根内 run_shell 信任免批（cwd 经 resolve_safe；黑名单仍 hard_deny）
    hitl_trust_workspace_shell: bool = True
    # S1-T0 POLICY：审批凭证默认有效期（秒）；过期后必须重新审批
    policy_approval_ttl_sec: float = 300.0
    # S1-T0 POLICY：Shell 命令命中显式联网操作时是否要求人工审批（即使开启工作根 shell 信任）
    policy_network_shell_require_approval: bool = True
    # S1-T1 PRIV-FILTER：敏感数据过滤总开关与五出口分控（检索/进模/外发/日志/记忆）
    privacy_filter_enabled: bool = True
    privacy_redact_index: bool = True
    privacy_redact_model_input: bool = True
    privacy_redact_outbound: bool = True
    privacy_redact_logs: bool = True
    privacy_redact_memory: bool = True
    # 纯本地模式：true 时禁止一切云端模型调用与云端降级（外部请求必须为 0）
    privacy_local_only: bool = False
    # 图片外发总许可：false 时即使文本允许云端，图片也默认禁止发往外部模型（需单独授权）
    privacy_allow_cloud_images: bool = False
    # HITL-DYN D4：同线程连续人拒达阈值 → 标 failed 走 replan；false 则只回喂 error
    hitl_reject_replan: bool = True
    # 连续拒绝次数阈值（默认 3）
    hitl_reject_replan_threshold: int = 3

    # 工具路径感知切批：同轮 tool_calls 按路径冲突分批，批间顺序、批内可并行
    tool_batch_path_aware: bool = True
    # L3 执行期路径读写锁（与切批互补；跨批/重试仍互斥）
    tool_path_lock: bool = True

    # PLAN-CLF：hybrid=规则高置信定案否则 LLM；rules=仅规则；llm=仅短调用
    plan_clf_mode: str = "hybrid"

    # QUERY-REWRITE：入口提问整理（normalize+rules+llm）；false 时节点直通原文
    query_rewrite_enabled: bool = True

    # SUBAGENT-EXP：Explore 小 Agent 内 ReAct 最大工具轮次（默认 8）
    explore_max_steps: int = 8
    # Explore 内多 query 并行检索（E4）；默认关
    explore_parallel_search: bool = False
    # 大/小检索路由：rules=仅规则（默认，不调 LLM）；llm=仅短调用；hybrid=高置信规则否则 LLM
    search_route_mode: str = "rules"

    # 重规划：同一 run 内最多进入 replan 节点的次数（达到后失败不再整表换计划）
    plan_max_replans: int = 2
    # 验证环：同一步评价失败最多几次后标 failed（再走 replan）；默认 3
    plan_step_max_retries: int = 3
    # tool_success=仅契约成功即推进；eval_pass=业务评价通过才推进（挂在 tools 内）
    plan_advance_mode: str = "eval_pass"
    # 任务级收工门禁（summarize 前 verify_task）；默认关，避免打断无计划/早 terminate 旧路径
    plan_verify_task_enabled: bool = False
    # 门禁开启时是否要求计划步全部 done
    plan_verify_require_plan_done: bool = True
    # None 语义由代码处理：配置用空串表示「跟计划文案」；true/false 强制
    # 这里用可选三态：auto | always | never
    plan_verify_tests_mode: str = "auto"
    # 改代码类任务收尾前证据门禁：本轮须有成功写入；需要测试时须在最后写入后跑通
    verify_edit_gate_enabled: bool = True
    # 同一轮最多拦截收尾的次数；达到后放行 summarize，但会在结果中标注未通过自检
    verify_edit_gate_max_blocks: int = 2
    # STEP-STOP T1：规则门禁通过后，用低档（本地）模型判断题目要求是否全部覆盖；默认关
    completion_judge_enabled: bool = False
    # 同一轮 AI 裁判最多挡回收尾的次数；达到后放行并在 end_reason 标注
    completion_judge_max_blocks: int = 2
    # 裁判输入（题目 + 改动文件内容 + 验证输出）字符预算，适配本地 8K 窗口
    completion_judge_max_chars: int = 6000
    # V6b：瞬时失败（超时/网络）在 tools 内自动重跑；逻辑失败不走此路径
    plan_tool_transient_retry_enabled: bool = True
    # 首次失败后再试几次（不含第一次）
    plan_tool_transient_max_retries: int = 2
    # V7：纯读工具只做 tool_ok，不做 file_*/shell 等重规则
    plan_eval_light_read: bool = True
    # V8：acceptance.type=llm_judge 时才调模型；默认关
    plan_eval_llm_judge_enabled: bool = False

    # CE-3：工具结果字符数 ≥ 该阈值则本机落盘，回喂路径+预览（可手动删产物，无自动 GC）
    tool_result_file_threshold: int = 1000
    tool_output_dir: str = "artifacts/tool_outputs"

    # 上下文投影：近窗回合数、Pointer 上限、摘要
    context_max_turns: int = 5
    context_pointer_max: int = 20
    context_summary_enabled: bool = True
    # rules | hybrid | llm；hybrid = 规则先挂上，攒批后再 LLM 压缩
    context_summary_mode: str = "hybrid"
    # hybrid/llm：待压缩回合数达到该值才调用 LLM（默认与近窗同长）
    context_summary_llm_batch: int = 5
    # true：每次 reason 把完整 invoke 消息写入 artifacts/projection_dumps
    context_dump_projection: bool = False
    # TOK-1：进模 token 硬上限；0=不额外限制（仍按 model_context_window 自动推导）
    context_token_budget: int = 0
    # 估算：chars / chars_per_token ≈ tokens（非真实 tokenizer）；中文+代码混排取 3 偏保守
    context_chars_per_token: float = 3.0
    # CTX-8K：模型上下文窗口（须与 vLLM --max-model-len 一致）；>0 时自动推导消息预算，0=关闭
    # 默认关闭：固定预留输出时工具定义 + NEXT_STEP 吃光预算，几乎每步被裁导致回退（见 12-19 记录）
    model_context_window: int = 0
    # CTX-8K：单次输出上限，经 extra_body 传 max_tokens；同时从窗口中预留；0=不设上限
    llm_max_output_tokens: int = 0
    # CTX-8K：抵消字符估算误差的安全余量（token）
    context_safety_margin: int = 256
    # CTX-8K-DYN：reason / summarize 按本步实际所用模型档案的窗口推导预算；false=走上面全局 CTX-8K 旧逻辑
    ctx_dyn_enabled: bool = True
    # CTX-8K-DYN：从窗口里给输出保底的 token 数（只保下限，不固定预留整段输出上限）
    ctx_min_output_tokens: int = 1024
    # READ-BEFORE-EDIT：str_replace / write_file 改已存在文件前须本轮已 read_file（或自己写过）；false=不拦
    read_before_edit_enabled: bool = True
    # RBE-STALE：读 / 写之后文件指纹变了（run_shell 或外部改过）也拦，要求重读；false=只查是否读过
    read_before_edit_stale_check: bool = True
    # S5-T3 RBE-RELAX（试验开关，默认关闭）：仅对未读过且唯一精确命中的 str_replace(replace_all=False) 放宽先读约束
    read_before_edit_relax_unique_str_replace: bool = False
    # S5-T1 ROUTE-AUTO（试验开关，默认关闭）：运行期仅按可见失败/自检/剩余预算自动升档
    route_auto_escalation_enabled: bool = False
    # LOCAL-ESCAPE：str_replace 的 old 找不到且疑似双重转义（字面 \n、无真换行）时还原一层再匹配；false=只报错提示
    str_replace_unescape_enabled: bool = True
    # STR-REPLACE-DIFF-HINT：str_replace 找不到 old 时逐行比对，报「第几行漏抄 / 不同」；false=只给最像的一行
    str_replace_diff_hint_enabled: bool = True
    # LONG-MEM V1：reason 旁注入长期记忆摘要的最大字符数；0=不注入
    long_mem_prompt_max_chars: int = 4000
    # LONG-MEM V2：开跑「记住规则」快路径（启发式触发 + LLM 抽取 + 写 agent.md）
    long_mem_rules_fastpath_enabled: bool = True
    # LONG-MEM V3：结束 persist 时抽取并写入 preferences.md
    long_mem_prefs_on_persist_enabled: bool = True
    # LONG-MEM-PRUNE P2：写入 Auto/偏好成功后轻量去重（仅压重复，不做冲突扫描）
    long_mem_prune_on_write: bool = True
    # LONG-MEM-PRUNE P2b：全量 prune 报告过期/误桶；false=这两栏为空
    long_mem_p2b_audit_enabled: bool = True
    # 带日期条目超过该天数视为过期（只报告不删）；0=关闭过期扫描
    long_mem_expire_days: int = 30
    # LONG-MEM-AGENTS-ALIAS：只读合并工作根 AGENTS.md / CLAUDE.md；false=不注入别名
    long_mem_alias_enabled: bool = True
    # REASON-TASK T1：reason 按 task_type 注入 policy；false=不注入
    reason_task_policy_enabled: bool = True
    # GATE-TRIGGER T0：任务类型分类 hybrid=规则高置信定案否则问本地小模型；rules=仅规则；llm=总问模型
    task_clf_mode: str = "hybrid"
    # 正文里漏出未解析的 <tool_call> 时：先宽容解析，失败则回喂提示让模型重发；false=按纯文本结束
    toolcall_fallback_enabled: bool = True
    # 同一步内因解析失败重新请求模型的最大次数
    toolcall_fallback_max_retries: int = 2
    # REASON-TASK T2：按类型收工具白名单；false=全量工具（仍受 HITL）
    reason_task_tool_filter_enabled: bool = True
    # PROMPT-SLIM T0：按需拼装精简 NEXT_STEP_PROMPT；false=回退旧全量提示词
    prompt_slim_enabled: bool = True

    # CE-6 / IDX-WS：语料范围 / 切块 / 索引产物（路径相对 workspace）
    # search_mode：workspace=扫整个工作区；corpus=只扫 search_corpus_dir（旧 Demo 兼容）
    search_mode: str = "workspace"
    # IDX-RECONCILE：检索前比对文件指纹，外部增删改也增量同步（需 search_incremental 同时为 true）
    search_reconcile_enabled: bool = True
    search_corpus_dir: str = "artifacts/corpus"
    search_index_dir: str = "artifacts/search_index"
    search_chunk_lines: int = 40  # 行窗长度
    search_chunk_overlap: int = 10  # 相邻块重叠行数
    # CHUNK-ROUTE：line=全员行窗（默认）；ast=仅.py AST；auto=按后缀路由（py/md/…）
    search_chunk_mode: str = "line"
    # 目录黑名单（逗号分隔；路径任一层同名即跳过，如 .venv；支持 * 通配，如 pytest-of-*）
    # eval_eng_runs / pytest-of-*：评测与 pytest 临时副本，内容大量重复
    search_ignore_dirs: str = (
        ".git,.venv,venv,node_modules,__pycache__,"
        ".pytest_cache,search_index,.idea,.vscode,"
        "eval_eng_runs,pytest-of-*"
    )
    # 文件 glob 白名单（逗号分隔；只索引匹配类型）
    search_globs: str = (
        "*.py,*.md,*.txt,*.json,*.yml,*.yaml,*.toml,"
        "*.java,*.ts,*.tsx,*.js,*.go"
    )
    # 安全阀：单文件过大→跳过该文件；整仓 chunk 过多→建索引报错
    search_max_file_bytes: int = 512_000
    search_max_chunks: int = 20000

    # EMB-1：仅 bge（http）。禁止 stub 回退；测 EMB 前须开隧道 18001→8001
    embedding_backend: str = "http"
    embedding_base_url: str = "http://127.0.0.1:18001/v1"
    embedding_api_key: str = "EMPTY"
    embedding_model: str = "bge-m3"
    embedding_timeout: float = 60.0
    # 实验室实测（Qwen 已占双卡大半显存时，2026-11-24 探针）：
    # - 单条到 ~2000～3000 字 + batch≤4 较稳；4000+ 或 batch=8 易 HTTP 500/OOM
    # - 服务端 500 时 embed 仍会自动拆半重试
    embedding_max_batch: int = 4
    embedding_max_chars: int = 2000

    # CE-6 hybrid：embedding 权重 alpha；BM25 权重为 1-alpha
    hybrid_alpha: float = 0.5
    # IDX-INC：写后按脏 path 增量刷新（P3 挂接；false=仅靠 rebuild）
    search_incremental: bool = True
    # 增量刷新后是否落盘 chunks/vectors（P2 refresh 使用）
    search_inc_persist: bool = True
    # VEC-DB：json=本地 vectors.json cosine；pgvector=向量写/读走 VM Postgres（BM25 仍本机 hybrid）
    search_vector_backend: str = "json"
    # postgresql://user:pass@host:5432/manus_vec ；backend=pgvector 时必填
    vec_db_url: str = ""
    # 须与 sql/manus_vec_v1.sql 中 vector(N) 一致（bge-m3=1024）
    vec_db_dim: int = 1024
    # EMB-CACHE T0：向量内容哈希缓存（复用 vec_db_url 同库 embed_cache 表）；false=关闭直算
    emb_cache_enabled: bool = True
    # EMB-CACHE T1：超过多少天没被命中就清掉（<=0 关闭该规则）
    emb_cache_ttl_days: int = 30
    # EMB-CACHE T1：缓存总行数上限，超出按最久未用删（<=0 关闭该规则）
    emb_cache_max_entries: int = 200_000

    # CRED-SCORE：工具结果统一可信度评估（rules；默认开）
    cred_score_enabled: bool = True
    cred_high_score_threshold: float = 0.55
    cred_low_score_threshold: float = 0.15
    # 可选来源白/黑名单（逗号分隔；命中 source 字段时用）
    cred_source_allowlist: str = ""
    cred_source_blocklist: str = ""

    # S2-T0～T6 多模态图片配置（支持功能开关独立回滚，首版仅收静态本地图片）
    multimodal_upload_enabled: bool = True
    multimodal_vision_routing_enabled: bool = True
    multimodal_max_images_per_turn: int = 4
    multimodal_max_image_bytes: int = 8 * 1024 * 1024
    multimodal_max_total_bytes: int = 20 * 1024 * 1024
    multimodal_max_pixels: int = 25_000_000
    multimodal_max_dimension: int = 8192
    multimodal_model_max_side: int = 1600
    multimodal_draft_ttl_sec: int = 3600
    multimodal_bound_ttl_sec: int = 86400
    multimodal_storage_dir: str = "artifacts/private_attachments"
    multimodal_max_drafts_per_owner: int = 32
    # S2-T4 视觉模型档案能力声明（默认保守；按实测或本地视觉服务配置）
    cloud_supports_vision: bool = True
    cloud_vision_max_images: int = 8
    cloud_vision_price_per_image_cny: float | None = None
    local_supports_vision: bool = False
    local_vision_max_images: int = 4
    local_vision_price_per_image_cny: float | None = 0.0
    deepseek_supports_vision: bool = False

    # S3-T0～T4 工作区隔离与变更审查配置
    workspace_isolation_enabled: bool = True
    workspace_storage_dir: str = "artifacts/workspaces"
    workspace_prefer_git_worktree: bool = True
    workspace_default_ttl_sec: int = 7 * 24 * 3600

    # S4-T0～T5 长任务恢复、持久化事件流与可观测性配置（增量 SQLite，不影响旧 checkpoint）
    runtime_events_sqlite_path: str = "artifacts/runtime/run_events.sqlite"
    run_resume_protocol_enabled: bool = True

    # ERR-1：工具契约失败摘要回喂（默认开；false 则不写 last_tool_errors / 不拼块）
    tool_failure_feedback_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    """进程内单例；测试里改环境后请调用 get_settings.cache_clear()。"""
    return Settings()


def resolve_model_profile(
    settings: Settings | None = None,
    profile: str | None = None,
) -> ModelProfile:
    """
    按档案名解析出对应的 :class:`ModelProfile`（支持 ``cloud`` / ``local`` / ``deepseek`` / ``deepseek_pro``）。

    - ``profile`` 为 ``None`` 时使用 ``settings.llm_profile``；
    - ``cloud`` 复用现有 ``openai_*`` / ``model_name`` / ``llm_enable_thinking``，保持向后兼容；
    - ``local`` 固定 ``enable_thinking=None``（实验室 vLLM 不认该字段）；
    - ``deepseek`` / ``deepseek_pro`` 共用 ``deepseek_*`` 连接字段，只是模型名不同，思考开关走 DeepSeek 风格；
    - 未知档案名抛 ``ValueError``，避免拼写错误静默落到错误模型。
    """
    s = settings or get_settings()
    name = (profile if profile is not None else s.llm_profile).strip().lower()
    if name == "cloud":
        cloud_vis = bool(getattr(s, "cloud_supports_vision", True))
        return ModelProfile(
            name="cloud",
            base_url=s.openai_base_url,
            api_key=s.openai_api_key,
            model_name=s.model_name,
            enable_thinking=s.llm_enable_thinking,
            context_window=int(s.model_context_window) or int(s.cloud_context_window),
            max_output_tokens=int(s.llm_max_output_tokens),
            supports_vision=cloud_vis,
            supported_image_formats=("image/png", "image/jpeg", "image/webp") if cloud_vis else (),
            max_images_per_request=int(getattr(s, "cloud_vision_max_images", 8)) if cloud_vis else 0,
            image_price_per_image_cny=getattr(s, "cloud_vision_price_per_image_cny", None),
            vendor_label="阿里云百炼（云端）",
        )
    if name == "local":
        local_vis = bool(getattr(s, "local_supports_vision", False))
        return ModelProfile(
            name="local",
            base_url=s.local_openai_base_url,
            api_key=s.local_openai_api_key,
            model_name=s.local_model_name,
            enable_thinking=None,
            context_window=int(s.local_context_window),
            max_output_tokens=int(s.local_max_output_tokens),
            supports_vision=local_vis,
            supported_image_formats=("image/png", "image/jpeg", "image/webp") if local_vis else (),
            max_images_per_request=int(getattr(s, "local_vision_max_images", 4)) if local_vis else 0,
            image_price_per_image_cny=getattr(s, "local_vision_price_per_image_cny", 0.0) if local_vis else None,
            vendor_label="本机/实验室 vLLM（本地）",
        )
    if name in ("deepseek", "deepseek_pro"):
        ds_vis = bool(getattr(s, "deepseek_supports_vision", False))
        return ModelProfile(
            name=name,
            base_url=s.deepseek_base_url,
            api_key=s.deepseek_api_key,
            model_name=s.deepseek_pro_model_name if name == "deepseek_pro" else s.deepseek_model_name,
            enable_thinking=s.deepseek_enable_thinking,
            context_window=int(s.deepseek_context_window),
            max_output_tokens=int(s.deepseek_max_output_tokens),
            thinking_style="deepseek",
            supports_vision=ds_vis,
            supported_image_formats=("image/png", "image/jpeg", "image/webp") if ds_vis else (),
            max_images_per_request=4 if ds_vis else 0,
            image_price_per_image_cny=None,
            vendor_label="DeepSeek（云端）",
        )
    raise ValueError(
        f"unknown llm profile: {name!r} (expected cloud / local / deepseek / deepseek_pro)"
    )
