"""S1-T1（PRIV-FILTER）：敏感数据过滤、五出口无明文扫描、图片单独授权与纯本地零外发测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.config import Settings, get_settings
from app.context.dump import dump_projected_messages
from app.context.events import EventLog, flush_event_log_sync
from app.context.long_mem.paths import agent_md_path, preferences_md_path
from app.context.long_mem.store import LongMemory
from app.graph.nodes import make_reason_node, make_summarize_node
from app.hitl.unified_policy import ApprovalStore, describe_tool_action
from app.llm import build_chat_model, invoke_responses, stream_chat
from app.routing.invoker import TierInvoker
from app.routing.tiers import tier_to_profile
from app.search.chunking import chunk_workspace
from app.search.hybrid import build_hybrid_index, save_hybrid_index
from app.security.privacy_filter import (
    PrivacyChannel,
    PrivacyViolationError,
    check_image_outbound_authorization,
    ensure_profile_allowed,
    is_path_blocked_for_channel,
    redact_messages,
    redact_text,
    redact_text_with_report,
)
from tests.conftest_embed import DeterministicTestEmbedder

# 全部使用明显的测试假凭据（仅用于验证脱敏引擎与防泄漏边界）
FAKE_OPENAI = "sk-proj-TestFakeOpenAiSecretToken1234567890"
FAKE_GITHUB = "ghp_FakeGitHubPatToken1234567890abcdef"
FAKE_AWS = "AKIAIOSFODNN7EXAMPLE"
FAKE_JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiJ0ZXN0LXVzZXItOTk5In0."
    "FakeSignatureSegment1234567890"
)
FAKE_BEARER = "FakeBearerSecretValue9876543210abcd"
FAKE_DB_PASS = "SuperFakeDbPass8899"
FAKE_KV_SECRET = "MyFakeServiceSecretValue7788"
FAKE_PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQCfakekeydata"
FAKE_PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    f"{FAKE_PEM_BODY}\n"
    "-----END RSA PRIVATE KEY-----"
)

ALL_FAKE_SECRETS = (
    FAKE_OPENAI,
    FAKE_GITHUB,
    FAKE_AWS,
    FAKE_JWT,
    FAKE_BEARER,
    FAKE_DB_PASS,
    FAKE_KV_SECRET,
    FAKE_PEM_BODY,
)


def _assert_no_plaintext_secrets(text: str, *, where: str) -> None:
    """断言目标文本中不残留任何测试假凭据明文。"""
    for secret in ALL_FAKE_SECRETS:
        assert secret not in text, f"plaintext secret leaked in {where}: {secret[:12]}..."


# ---------------------------------------------------------------------------
# 1. 文本脱敏引擎与分出口独立开关
# ---------------------------------------------------------------------------


def test_redact_text_covers_major_secret_patterns_without_false_positives() -> None:
    """主流密钥、令牌、私钥、连接串密码与敏感 KV 全部脱敏，且不误伤代码表达式。"""
    raw = (
        f"openai={FAKE_OPENAI}\n"
        f"github={FAKE_GITHUB}\n"
        f"aws={FAKE_AWS}\n"
        f"jwt={FAKE_JWT}\n"
        f"Authorization: Bearer {FAKE_BEARER}\n"
        f"db=postgresql://manus:{FAKE_DB_PASS}@db.internal:5432/prod\n"
        f"SERVICE_API_KEY={FAKE_KV_SECRET}\n"
        f"{FAKE_PEM}\n"
        'code_expr = os.getenv("OPENAI_API_KEY")\n'
        "safe_label = settings.api_key\n"
    )
    res = redact_text_with_report(raw, channel=PrivacyChannel.MODEL_INPUT)
    _assert_no_plaintext_secrets(res.text, where="redact_text")
    assert res.redaction_count >= 8
    assert "openai_key" in res.matched_rules
    assert "github_token" in res.matched_rules
    assert "private_key" in res.matched_rules
    assert "connection_password" in res.matched_rules
    # 代码表达式保留原样，不误伤
    assert 'os.getenv("OPENAI_API_KEY")' in res.text
    assert "settings.api_key" in res.text

    # 单出口开关独立控制：仅关闭 LOG 脱敏不影响 INDEX/MEMORY
    s_no_log = Settings(privacy_redact_logs=False, privacy_redact_index=True)
    assert FAKE_OPENAI in redact_text(
        FAKE_OPENAI, channel=PrivacyChannel.LOG, settings=s_no_log
    )
    assert FAKE_OPENAI not in redact_text(
        FAKE_OPENAI, channel=PrivacyChannel.INDEX, settings=s_no_log
    )


# ---------------------------------------------------------------------------
# 2. 出口 1：检索入库（禁读样本不入库 + 索引文本无明文）
# ---------------------------------------------------------------------------


def test_index_channel_blocks_fs_scope_files_and_redacts_chunks(tmp_path: Path) -> None:
    """放入禁读文件与含假令牌源码，建索引后扫描 chunks 与落盘文件均无明文。"""
    # 禁读样本（FS-SCOPE + .env.*）
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={FAKE_OPENAI}\n", encoding="utf-8")
    (tmp_path / ".env.production").write_text(
        f"GITHUB_TOKEN={FAKE_GITHUB}\n", encoding="utf-8"
    )
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "id_rsa").write_text(FAKE_PEM, encoding="utf-8")
    (tmp_path / "cert.pem").write_text(FAKE_PEM, encoding="utf-8")
    (tmp_path / "private.key").write_text(FAKE_PEM, encoding="utf-8")

    # 允许索引的文件，但内部混入假令牌
    (tmp_path / "service.py").write_text(
        (
            "def connect():\n"
            f'    token = "{FAKE_OPENAI}"\n'
            f'    gh = "{FAKE_GITHUB}"\n'
            f'    dsn = "postgresql://user:{FAKE_DB_PASS}@localhost:5432/app"\n'
            f'    SERVICE_API_KEY = "{FAKE_KV_SECRET}"\n'
            "    return token, gh, dsn, SERVICE_API_KEY\n"
        ),
        encoding="utf-8",
    )
    # 样例 .env.example 允许判定为非禁读
    example_env = tmp_path / ".env.example"
    example_env.write_text("OPENAI_API_KEY=<your-key>\n", encoding="utf-8")
    assert is_path_blocked_for_channel(example_env, PrivacyChannel.INDEX) is None
    assert is_path_blocked_for_channel(tmp_path / ".env", PrivacyChannel.INDEX) is not None
    assert is_path_blocked_for_channel(tmp_path / ".env.production", PrivacyChannel.INDEX) is not None

    s = Settings(
        workspace_root=str(tmp_path),
        search_mode="workspace",
        search_globs="*.py,*.md,*.txt,.env*,*.pem,*.key,id_rsa",
    )
    chunks = chunk_workspace(settings=s, workspace=tmp_path)
    paths = {c.path for c in chunks}
    assert "service.py" in paths
    for forbidden in (".env", ".env.production", ".ssh/id_rsa", "cert.pem", "private.key"):
        assert forbidden not in paths

    combined_chunks = "\n".join(c.text for c in chunks)
    _assert_no_plaintext_secrets(combined_chunks, where="workspace chunks")
    assert "[REDACTED:openai_key]" in combined_chunks

    # 进一步走完 hybrid 索引落盘，扫描落盘 chunks.json
    index_dir = tmp_path / "artifacts" / "search_index"
    hybrid = build_hybrid_index(
        settings=s,
        workspace=tmp_path,
        embedder=DeterministicTestEmbedder(),
    )
    save_hybrid_index(hybrid, index_dir=index_dir, settings=s)
    persisted_chunks = (index_dir / "chunks.json").read_text(encoding="utf-8")
    _assert_no_plaintext_secrets(persisted_chunks, where="persisted chunks.json")


# ---------------------------------------------------------------------------
# 3. 出口 2 & 3：进模上下文与外发请求无明文
# ---------------------------------------------------------------------------


class _CapturingChatModel:
    """捕获实际发往模型的消息列表并返回固定文本（支持 bind_tools / bind / stream / invoke）。"""

    def __init__(self, reply: AIMessage) -> None:
        self._reply = reply
        self.captured_calls: list[Any] = []

    def bind_tools(self, _tools: list) -> "_CapturingChatModel":
        return self

    def bind(self, **_kwargs: Any) -> "_CapturingChatModel":
        return self

    def invoke(self, messages: Any, **_kwargs: Any) -> AIMessage:
        self.captured_calls.append(messages)
        return self._reply

    def stream(self, messages: Any, **_kwargs: Any):
        self.captured_calls.append(messages)
        yield self._reply


def test_model_input_and_outbound_requests_redact_secrets(
    tmp_path: Path, monkeypatch
) -> None:
    """reason、summarize、TierInvoker、stream_chat、invoke_responses 发出请求均无明文。"""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("CONTEXT_DUMP_PROJECTION", "false")
    get_settings.cache_clear()

    secret_blob = (
        f"请排查 token={FAKE_OPENAI} gh={FAKE_GITHUB} aws={FAKE_AWS} "
        f"jwt={FAKE_JWT} Bearer {FAKE_BEARER} "
        f"postgresql://u:{FAKE_DB_PASS}@db/x SERVICE_API_KEY={FAKE_KV_SECRET}\n{FAKE_PEM}"
    )

    # (a) reason 节点
    reason_model = _CapturingChatModel(AIMessage(content="ok"))
    reason_node = make_reason_node(reason_model, [], profile_name="cloud")
    reason_node(
        {
            "messages": [
                HumanMessage(content=secret_blob),
                ToolMessage(content=secret_blob, name="read_file", tool_call_id="c1"),
            ],
            "step": 0,
            "max_steps": 4,
            "step_logs": [],
        }
    )
    assert reason_model.captured_calls
    sent_reason = "\n".join(str(m.content) for m in reason_model.captured_calls[0])
    _assert_no_plaintext_secrets(sent_reason, where="reason outbound request")
    assert "[REDACTED:openai_key]" in sent_reason

    # (b) summarize 节点
    sum_model = _CapturingChatModel(AIMessage(content="总结完成"))
    sum_node = make_summarize_node(sum_model, profile_name="local")
    sum_node(
        {
            "messages": [
                HumanMessage(content=secret_blob),
                ToolMessage(content=secret_blob, name="read_file", tool_call_id="c2"),
            ],
            "status": "completed",
            "end_reason": "done",
            "step_logs": [f"step1: leaked {FAKE_OPENAI}"],
        }
    )
    assert sum_model.captured_calls
    sent_sum = "\n".join(str(m.content) for m in sum_model.captured_calls[0])
    _assert_no_plaintext_secrets(sent_sum, where="summarize model request")

    # (c) TierInvoker.invoke
    captured_invoker: list[Any] = []

    def _factory(_profile: str, _cbs: list[Any]):
        m = _CapturingChatModel(AIMessage(content="invoked"))
        captured_invoker.append(m)
        return m

    invoker = TierInvoker(settings=Settings(privacy_local_only=False), model_factory=_factory)
    invoker.invoke([HumanMessage(content=secret_blob)], tier="high", node="reason")
    sent_tier = "\n".join(str(m.content) for m in captured_invoker[0].captured_calls[0])
    _assert_no_plaintext_secrets(sent_tier, where="TierInvoker request")

    # (d) stream_chat & invoke_responses
    captured_raw: list[Any] = []

    class _FakeOpenAIClient:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create_chat)
            )
            self.responses = SimpleNamespace(create=self._create_resp)

        def _create_chat(self, **kwargs: Any):
            captured_raw.append(kwargs)
            return []

        def _create_resp(self, **kwargs: Any):
            captured_raw.append(kwargs)
            return SimpleNamespace(output=[], usage=None)

    fake_client = _FakeOpenAIClient()
    s_cloud = Settings(privacy_local_only=False)
    list(
        stream_chat(
            [{"role": "user", "content": secret_blob}],
            settings=s_cloud,
            profile="cloud",
            client=fake_client,
        )
    )
    invoke_responses(
        secret_blob,
        settings=s_cloud,
        profile="cloud",
        client=fake_client,
    )
    _assert_no_plaintext_secrets(str(captured_raw), where="stream_chat / invoke_responses")


# ---------------------------------------------------------------------------
# 4. 出口 4 & 5：Trace/事件日志、投影导出与长期记忆磁盘无明文
# ---------------------------------------------------------------------------


def test_trace_export_and_long_memory_have_no_plaintext_secrets(tmp_path: Path) -> None:
    """扫描事件日志 .jsonl、投影导出 .json 与长期记忆 agent.md / preferences.md 均无明文。"""
    secret_line = (
        f"key={FAKE_OPENAI} gh={FAKE_GITHUB} aws={FAKE_AWS} jwt={FAKE_JWT} "
        f"Bearer {FAKE_BEARER} postgresql://u:{FAKE_DB_PASS}@h/d "
        f"SECRET_KEY={FAKE_KV_SECRET}\n{FAKE_PEM}"
    )

    # EventLog / Trace 落盘
    log = EventLog(run_id="priv-run-1")
    log.add("run_start", prompt=secret_line)
    log.add("step_log", index=1, text=f"observed {FAKE_OPENAI}")
    log.add("run_end", final_answer=f"done with {FAKE_GITHUB}")
    trace_path = flush_event_log_sync(log, directory=tmp_path / "event_logs")
    trace_text = trace_path.read_text(encoding="utf-8")
    _assert_no_plaintext_secrets(trace_text, where="EventLog jsonl")
    assert "[REDACTED:openai_key]" in trace_text

    # Projection dump 导出落盘
    dump_path = dump_projected_messages(
        [
            HumanMessage(content=secret_line),
            ToolMessage(content=secret_line, name="read_file", tool_call_id="t1"),
        ],
        step=1,
        extra={"note": secret_line},
        directory=tmp_path / "projection_dumps",
    )
    dump_text = dump_path.read_text(encoding="utf-8")
    _assert_no_plaintext_secrets(dump_text, where="projection dump json")
    assert "[REDACTED:private_key]" in dump_text

    # 长期记忆（agent.md & preferences.md）
    mem = LongMemory()
    s = Settings(workspace_root=str(tmp_path), long_mem_prune_on_write=False)
    mem.append_auto_rules(
        [f"部署时不要暴露 {FAKE_OPENAI} 与 {FAKE_GITHUB} 和 postgresql://u:{FAKE_DB_PASS}@h/d"],
        workspace=tmp_path,
        settings=s,
    )
    mem.append_preferences(
        [f"测试账号不要写 SERVICE_API_KEY={FAKE_KV_SECRET} 或 Bearer {FAKE_BEARER}"],
        workspace=tmp_path,
        settings=s,
    )
    agent_md = agent_md_path(tmp_path).read_text(encoding="utf-8")
    prefs_md = preferences_md_path(tmp_path).read_text(encoding="utf-8")
    _assert_no_plaintext_secrets(agent_md, where="agent.md")
    _assert_no_plaintext_secrets(prefs_md, where="preferences.md")
    assert "[REDACTED:openai_key]" in agent_md
    assert "[REDACTED:secret_kv]" in prefs_md


# ---------------------------------------------------------------------------
# 5. 图片外发单独授权
# ---------------------------------------------------------------------------


def test_image_outbound_requires_separate_authorization(tmp_path: Path) -> None:
    """本地允许；云端默认拒绝；开总开关后仍需针对图片单独授权；纯本地一律拒绝。"""
    s_default = Settings(privacy_local_only=False, privacy_allow_cloud_images=False)
    assert check_image_outbound_authorization("local", settings=s_default).allowed is True
    chk_disabled = check_image_outbound_authorization(
        "cloud", image_authorized=True, settings=s_default
    )
    assert chk_disabled.allowed is False
    assert chk_disabled.decision == "deny"

    # 允许云端图片但未单独授权 → ask（文本外发许可不覆盖图片）
    s_allow = Settings(privacy_local_only=False, privacy_allow_cloud_images=True)
    chk_no_consent = check_image_outbound_authorization(
        "cloud", image_authorized=False, settings=s_allow
    )
    assert chk_no_consent.allowed is False
    assert chk_no_consent.decision == "ask"

    # 显式单独授权或绑定凭证 → allow
    chk_explicit = check_image_outbound_authorization(
        "cloud", image_authorized=True, settings=s_allow
    )
    assert chk_explicit.allowed is True

    store = ApprovalStore()
    desc = describe_tool_action(
        "image_outbound", {"attachment_id": "img-1"}, workspace_root=tmp_path, task_id="t1"
    )
    grant = store.issue(desc, ttl_sec=60.0)
    chk_grant = check_image_outbound_authorization(
        "cloud",
        settings=s_allow,
        grant_id=grant.grant_id,
        descriptor=desc,
        approval_store=store,
    )
    assert chk_grant.allowed is True

    # 纯本地模式即使开了云端图片开关和显式授权也必须拒绝
    s_local_only = Settings(privacy_local_only=True, privacy_allow_cloud_images=True)
    chk_local_only = check_image_outbound_authorization(
        "cloud", image_authorized=True, settings=s_local_only
    )
    assert chk_local_only.allowed is False
    assert chk_local_only.decision == "deny"


# ---------------------------------------------------------------------------
# 6. 纯本地模式：严禁云端降级，外部请求计数严格为 0
# ---------------------------------------------------------------------------


def test_local_only_mode_forbids_cloud_fallback_and_zero_external_calls() -> None:
    """PRIVACY_LOCAL_ONLY=true 时路由锁死 local，显式云端调用在发请求前阻断，外部请求数为 0。"""
    s = Settings(
        privacy_local_only=True,
        llm_tier_low="local",
        llm_tier_mid="deepseek",
        llm_tier_high="cloud",
        local_openai_base_url="http://127.0.0.1:18000/v1",
    )

    # 1) 档位路由全部锁定 local，不降级/升级到云端
    assert tier_to_profile("low", s) == "local"
    assert tier_to_profile("mid", s) == "local"
    assert tier_to_profile("high", s) == "local"

    external_calls = 0
    local_calls = 0

    def _counting_factory(profile: str, _cbs: list[Any]):
        nonlocal external_calls, local_calls
        if profile == "local":
            local_calls += 1
        else:
            external_calls += 1
        return _CapturingChatModel(AIMessage(content="local-only"))

    invoker = TierInvoker(settings=s, model_factory=_counting_factory)
    for tier in ("low", "mid", "high"):
        invoker.invoke([HumanMessage(content="hi")], tier=tier, node="reason")
    assert local_calls >= 1
    assert external_calls == 0

    # 2) 显式尝试构建/调用云端模型全部在发请求前抛出 PrivacyViolationError
    class _CountingExternalClient:
        def __init__(self) -> None:
            self.calls = 0
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._boom)
            )
            self.responses = SimpleNamespace(create=self._boom)

        def _boom(self, **_kwargs: Any):
            self.calls += 1
            return []

    ext_client = _CountingExternalClient()

    with pytest.raises(PrivacyViolationError):
        build_chat_model(s, profile="cloud")
    with pytest.raises(PrivacyViolationError):
        build_chat_model(s, profile="deepseek")
    with pytest.raises(PrivacyViolationError):
        list(
            stream_chat(
                [{"role": "user", "content": "hi"}],
                settings=s,
                profile="cloud",
                client=ext_client,
            )
        )
    with pytest.raises(PrivacyViolationError):
        invoke_responses("hi", settings=s, profile="cloud", client=ext_client)
    assert ext_client.calls == 0

    # 3) 伪装成 local 但指向外部域名同样拦截
    s_spoofed = Settings(
        privacy_local_only=True,
        local_openai_base_url="https://api.external.example.com/v1",
    )
    with pytest.raises(PrivacyViolationError):
        ensure_profile_allowed("local", settings=s_spoofed)
