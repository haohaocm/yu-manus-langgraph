"""应用配置：从环境变量 / .env 加载（pydantic-settings）。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """与 .env.example 字段对应；改配置后需 clear get_settings 缓存。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OpenAI 兼容：本机隧道 → 实验室 vLLM Qwen
    openai_base_url: str = "http://127.0.0.1:18000/v1"
    openai_api_key: str = "EMPTY"
    model_name: str = "/home/data/data_taihy/Qwen2.5-32B-AWQ"
    max_steps: int = 10

    # MCP 网关；enabled=false 时用本地 add/echo 做离线演示
    mcp_gateway_url: str = "http://127.0.0.1:8090/mcp"
    mcp_enabled: bool = False
    mcp_caller_id: str = "yu-manus-langgraph"

    api_host: str = "127.0.0.1"
    api_port: int = 8200

    # CE-2.1：Agent 可读写沙箱根。默认 artifacts/agent_workspace（勿用仓库根，避免作文等落到源码旁）
    # 相对路径相对仓库根解析；要改真实工程时设 WORKSPACE_ROOT=目标路径
    workspace_root: str = "artifacts/agent_workspace"

    # CA-1：写文件安全阀（S1 纯函数；S2 再挂工具）
    max_write_bytes: int = 512_000  # UTF-8 编码后上限
    write_backup: bool = True  # 覆盖前写 *.ca1.bak

    # CA-2：受控 shell
    shell_timeout_sec: float = 60.0
    shell_max_output_chars: int = 80_000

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
    # TOK-1：进模 token 硬上限；0=关闭裁剪。换模型时按窗口调大（宜宽不宜紧）
    context_token_budget: int = 0
    # 估算：chars / chars_per_token ≈ tokens（非真实 tokenizer）
    context_chars_per_token: float = 4.0
    # LONG-MEM V1：reason 旁注入长期记忆摘要的最大字符数；0=不注入
    long_mem_prompt_max_chars: int = 4000
    # LONG-MEM V2：开跑「记住规则」快路径（启发式触发 + LLM 抽取 + 写 agent.md）
    long_mem_rules_fastpath_enabled: bool = True
    # LONG-MEM V3：结束 persist 时抽取并写入 preferences.md
    long_mem_prefs_on_persist_enabled: bool = True

    # CE-6 / IDX-WS：语料范围 / 切块 / 索引产物（路径相对 workspace）
    # search_mode：workspace=扫整个工作区；corpus=只扫 search_corpus_dir（旧 Demo 兼容）
    search_mode: str = "workspace"
    search_corpus_dir: str = "artifacts/corpus"
    search_index_dir: str = "artifacts/search_index"
    search_chunk_lines: int = 40  # 行窗长度
    search_chunk_overlap: int = 10  # 相邻块重叠行数
    # CHUNK-ROUTE：line=全员行窗（默认）；ast=仅.py AST；auto=按后缀路由（py/md/…）
    search_chunk_mode: str = "line"
    # 目录黑名单（逗号分隔；路径任一层同名即跳过，如 .venv）
    search_ignore_dirs: str = (
        ".git,.venv,venv,node_modules,__pycache__,"
        ".pytest_cache,search_index,.idea,.vscode"
    )
    # 文件 glob 白名单（逗号分隔；只索引匹配类型）
    search_globs: str = (
        "*.py,*.md,*.txt,*.json,*.yml,*.yaml,*.toml,"
        "*.java,*.ts,*.tsx,*.js,*.go"
    )
    # 安全阀：单文件过大→跳过该文件；整仓 chunk 过多→建索引报错
    search_max_file_bytes: int = 512_000
    search_max_chunks: int = 8000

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

    # CRED-SCORE：工具结果统一可信度评估（rules；默认开）
    cred_score_enabled: bool = True
    cred_high_score_threshold: float = 0.55
    cred_low_score_threshold: float = 0.15
    # 可选来源白/黑名单（逗号分隔；命中 source 字段时用）
    cred_source_allowlist: str = ""
    cred_source_blocklist: str = ""

    # ERR-1：工具契约失败摘要回喂（默认开；false 则不写 last_tool_errors / 不拼块）
    tool_failure_feedback_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    """进程内单例；测试里改环境后请调用 get_settings.cache_clear()。"""
    return Settings()
