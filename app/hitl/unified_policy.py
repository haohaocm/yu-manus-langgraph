"""
S1-T0（POLICY）：统一授权引擎（Unified Policy Engine）。

将 Agent 工具、工作区 HTTP API（/workspace/*）、受控 Shell 命令与 MCP 动态调用
收口到同一套动作描述（ActionDescriptor）与裁决函数（evaluate_action）：

1. 五类动作（ActionCategory）：
   - read：只读查询（文件读、列目录、grep、检索、只读 MCP、控制工具）
   - write：本地文件写入或替换
   - exec：本地 Shell 命令执行
   - network：含显式网络通信/远程传输的命令或动作
   - remote_side_effect：可能产生远程副作用的 MCP / 未知动态工具

2. 三态结论（PolicyDecision）：
   - allow：放行执行
   - ask：必须经过人工审批（或携带有效绑定审批凭证 ApprovalGrant）
   - deny：硬拒绝（审批凭证不可绕过）

3. 审批绑定（ApprovalGrant / ApprovalStore）：
   - 绑定参数摘要（action_digest）、工作区（workspace_root）、任务归属（task_id / run_id）
     及有效期（expires_at = issued_at + ttl_sec）与使用次数（max_uses）。
   - 参数变化、工作区变化、跨任务复用、超时过期或次数耗尽均需重新判断。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping

from app.config import Settings, get_settings
from app.tools.path_sandbox import (
    PathSandboxError,
    get_workspace_root,
    resolve_read_safe,
    resolve_safe,
)


class ActionCategory(str, Enum):
    """统一动作五分类（与 S1-T0 契约一致）。"""

    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    NETWORK = "network"
    REMOTE_SIDE_EFFECT = "remote_side_effect"


class PolicyDecision(str, Enum):
    """统一授权三态结论。"""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class ActionSource(str, Enum):
    """动作来源入口（用于审计与解释授权来源）。"""

    AGENT_TOOL = "agent_tool"
    WORKSPACE_API = "workspace_api"
    SHELL = "shell"
    MCP = "mcp"


# ---------------------------------------------------------------------------
# 工具名分组（按意图归类，兼容旧 HITL 策略）
# ---------------------------------------------------------------------------

READONLY_TOOLS = frozenset(
    {
        "workspace_info",
        "semantic_search",
        "explore_codebase",
        "mcp_list_tools",
        "mcp_tool_schema",
    }
)
FS_READ_TOOLS = frozenset({"read_file", "list_dir", "grep"})
WRITE_TOOLS = frozenset({"write_file", "str_replace"})
SHELL_TOOLS = frozenset({"run_shell"})
CONTROL_TOOLS = frozenset({"terminate", "add", "echo"})
MCP_MUTATING_TOOLS = frozenset({"mcp_call", "mcp_call_many"})


# ---------------------------------------------------------------------------
# Shell 黑名单（硬拒）与显式网络命令识别（network 类）
# ---------------------------------------------------------------------------

SHELL_DENY_SUBSTRINGS: tuple[str, ...] = (
    "rm -rf",
    "rm -fr",
    "mkfs",
    "shutdown",
    "reboot",
    "poweroff",
    "dd if=",
    ":(){",  # fork bomb 开头
    "format ",
    "format.com",
    "del /f /s /q",
    "rd /s /q",
    "rmdir /s",
    "remove-item -recurse",
    "ri -recurse",
    "curl | sh",
    "curl|sh",
    "wget | sh",
    "wget|sh",
    "invoke-expression",
    "iex(",
)

SHELL_DENY_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(r">\s*/etc/", re.I),
    re.compile(r">\s*/boot/", re.I),
    re.compile(r"chmod\s+-R\s+777\s+/", re.I),
    re.compile(r"\b(?:curl|wget)\b[^;\n]*\|\s*(?:ba|z|da|a)?sh\b", re.I),
)

# 显式网络通信/远程传输命令（命中时归类包含 ActionCategory.NETWORK）
_NETWORK_CMD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "network_cli",
        re.compile(
            r"(?:^|[;&|]\s*|\$\(\s*)"
            r"(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|"
            r"ssh|scp|sftp|rsync|nc|ncat|netcat|telnet|ftp)\b",
            re.I,
        ),
    ),
    (
        "package_network_install",
        re.compile(
            r"(?:^|[;&|]\s*)"
            r"(?:(?:python(?:3)?\s+-m\s+)?pip(?:3)?\s+install|"
            r"uv\s+pip\s+install|"
            r"(?:npm|pnpm|yarn)\s+(?:install|ci|add))\b",
            re.I,
        ),
    ),
    (
        "git_remote_op",
        re.compile(
            r"(?:^|[;&|]\s*)git\s+(?:clone|fetch|pull|push)\b",
            re.I,
        ),
    ),
    (
        "python_http_client",
        re.compile(
            r"\b(?:urllib\.request\.urlopen|requests\.(?:get|post|put|delete|patch|request)|"
            r"httpx\.(?:get|post|put|delete|patch|request|Client|AsyncClient))\b",
            re.I,
        ),
    ),
)

# 动态/MCP 名称与说明书启发式
READONLY_NAME_RE = re.compile(
    r"(^|[_\-.])(list|get|read|fetch|query|search|describe|schema|catalog)([_\-.]|$)",
    re.I,
)
MUTATE_HINT_RE = re.compile(
    r"(?:^|[^a-z0-9])(delete|remove|unlink|drop|write|update|put|post|patch|exec|execute|"
    r"command|shell|run|upload|send|create|mkdir|rmdir|chmod|chown)(?:[^a-z0-9]|$)",
    re.I,
)


def match_shell_blacklist(command: str) -> str | None:
    """
    若命令命中毁灭性黑名单，返回命中原因；否则返回 None。

    供统一策略、旧 HITL 策略与工作区 API 共用，确保各入口硬拒口径一致。
    """
    if not command:
        return None
    lowered = command.lower()
    for frag in SHELL_DENY_SUBSTRINGS:
        if frag.lower() in lowered:
            return f"shell blacklist hit: contains {frag!r}"
    for pat in SHELL_DENY_REGEXES:
        if pat.search(command):
            return f"shell blacklist hit: pattern {pat.pattern!r}"
    return None


def match_network_shell(command: str) -> str | None:
    """
    识别 Shell 命令中的显式网络访问/远程传输动作。

    命中返回规则名（如 ``network_cli``），否则返回 None。
    """
    if not command:
        return None
    for label, pat in _NETWORK_CMD_PATTERNS:
        if pat.search(command):
            return label
    return None


def extract_shell_command(args: Mapping[str, Any] | None) -> str:
    """从参数字典中提取命令文本（兼容 command / cmd / shell 键名）。"""
    if not args:
        return ""
    for key in ("command", "cmd", "shell"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _normalize_workspace_root(
    workspace_root: Path | str | None,
    *,
    settings: Settings | None = None,
) -> str:
    """将工作区路径统一解析为规范化绝对路径字符串。"""
    if workspace_root is not None and str(workspace_root).strip():
        return str(Path(workspace_root).resolve())
    return str(get_workspace_root(settings).resolve())


def _normalize_rel_path(path: str) -> str:
    """
    对用于摘要计算的路径做轻量规范化（统一斜杠、去首尾空白与无意义前导 ./）。

    不消解 ``..``，避免掩盖路径出逃意图。
    """
    text = (path or "").strip().replace("\\", "/")
    while text.startswith("./") and len(text) > 2:
        text = text[2:]
    if text in {"", "./"}:
        return ""
    return text


def _parse_json_object(raw: Any) -> dict[str, Any]:
    """解析 JSON 对象字符串；已是 dict 则拷贝，失败返回空 dict。"""
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return dict(data) if isinstance(data, dict) else {}


def _schema_blob(schema: Mapping[str, Any] | str | None) -> str:
    """把可选 schema（dict 或 JSON 字符串）规整为小写检索文本。"""
    if schema is None:
        return ""
    if isinstance(schema, str):
        return schema.strip().lower()
    parts: list[str] = []
    for key in ("name", "description", "title"):
        val = schema.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    props = schema.get("input_schema") or schema.get("properties") or {}
    if isinstance(props, dict):
        if "properties" in props and isinstance(props["properties"], dict):
            props = props["properties"]
        parts.extend(str(k) for k in props.keys())
        for v in props.values():
            if isinstance(v, dict) and isinstance(v.get("description"), str):
                parts.append(v["description"])
    return " ".join(parts).lower()


def _args_text_blob(args: Mapping[str, Any] | None) -> str:
    """将参数树递归展平为纯文本，供黑名单与写操作关键词扫描。"""
    if not args:
        return ""
    chunks: list[str] = []

    def _walk(obj: Any, depth: int = 0) -> None:
        if depth > 4:
            return
        if isinstance(obj, str):
            chunks.append(obj)
        elif isinstance(obj, Mapping):
            for k, v in obj.items():
                chunks.append(str(k))
                _walk(v, depth + 1)
        elif isinstance(obj, (list, tuple)):
            for x in obj[:40]:
                _walk(x, depth + 1)
        elif obj is not None:
            chunks.append(str(obj))

    _walk(dict(args))
    return "\n".join(chunks)


def _looks_readonly_dynamic(tool_name: str, schema_text: str) -> bool:
    """判断动态/MCP 工具名称与说明书是否表现为只读操作。"""
    name = (tool_name or "").strip()
    if name in READONLY_TOOLS:
        return True
    if READONLY_NAME_RE.search(name.replace(" ", "_")):
        return True
    if schema_text and READONLY_NAME_RE.search(schema_text.replace(" ", "_")):
        if not MUTATE_HINT_RE.search(schema_text):
            return True
    return False


def compute_action_digest(
    action: str,
    category: ActionCategory,
    normalized_args: Mapping[str, Any],
) -> str:
    """
    计算动作的稳定 SHA-256 参数摘要（args_digest）。

    同一逻辑动作无论从 Agent 工具还是工作区 API 发起，只要 action、category
    与规范化参数一致，摘要即一致；参数任意字段变化则摘要立即变化。
    """
    payload = {
        "action": action,
        "category": category.value,
        "args": normalized_args,
    }
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionDescriptor:
    """
    跨入口统一动作描述对象。

    - action：规范化动作语义（如 ``fs.read`` / ``fs.write`` / ``fs.replace`` / ``shell.exec`` / ``mcp.call``）
    - tool_name：原始工具或接口操作名
    - category：主类别（read / write / exec / network / remote_side_effect）
    - categories：动作涉及的全部类别元组（如带联网命令的 shell 为 (EXEC, NETWORK)）
    - source：调用入口来源（agent_tool / workspace_api / shell / mcp）
    - args：已规范化的参数字典（参与 args_digest 计算）
    - workspace_root：规范化后的工作区绝对路径
    - target_path：目标文件或目录路径（可选）
    - command：Shell 命令原文（可选）
    - task_id：当前任务 / 会话标识（用于防止跨任务复用审批）
    - run_id：当前运行轮次标识（可选）
    - schema：可选动态工具/MCP schema
    - strict_workspace_read：True 时只读路径也强制受工作区根约束（供 /workspace/* API 使用）
    """

    action: str
    tool_name: str
    category: ActionCategory
    categories: tuple[ActionCategory, ...]
    source: ActionSource
    args: dict[str, Any]
    workspace_root: str
    target_path: str = ""
    command: str = ""
    task_id: str = ""
    run_id: str = ""
    schema: Mapping[str, Any] | str | None = None
    strict_workspace_read: bool = False

    @property
    def args_digest(self) -> str:
        """当前动作描述对应的稳定参数摘要（SHA-256 hex）。"""
        return compute_action_digest(self.action, self.category, self.args)


@dataclass(frozen=True)
class PolicyResult:
    """
    统一授权引擎的裁决结果。

    包含三态决策（allow/ask/deny）、动作类别、原因说明、授权来源（policy_source）、
    兼容旧前端的风险标签（risk）以及审批绑定指纹（action_digest/workspace_root/grant_id）。
    """

    decision: PolicyDecision
    category: ActionCategory
    categories: tuple[ActionCategory, ...]
    reason: str
    policy_source: str
    risk: str = "none"
    action_digest: str = ""
    workspace_root: str = ""
    grant_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转为可 JSON 序列化字典，便于日志、SSE 与 API 审计输出。"""
        return {
            "decision": self.decision.value,
            "category": self.category.value,
            "categories": [c.value for c in self.categories],
            "reason": self.reason,
            "policy_source": self.policy_source,
            "risk": self.risk,
            "action_digest": self.action_digest,
            "workspace_root": self.workspace_root,
            "grant_id": self.grant_id,
        }


@dataclass
class ApprovalGrant:
    """
    绑定式审批凭证：强绑定参数摘要、工作区、任务归属与有效期（TTL）。

    任何一项不匹配或超过有效期/次数上限，均不得放行，必须重新审批。
    """

    grant_id: str
    action_digest: str
    workspace_root: str
    task_id: str
    run_id: str
    action: str
    category: ActionCategory
    issued_at: float
    expires_at: float
    max_uses: int = 1
    used_count: int = 0
    note: str = ""

    def is_expired(self, now: float) -> bool:
        """判断当前时刻是否已超过凭证有效期。"""
        return now >= self.expires_at

    def is_exhausted(self) -> bool:
        """判断凭证可用次数是否已耗尽。"""
        return self.used_count >= self.max_uses


class ApprovalStore:
    """
    线程安全的审批凭证存储与核验器。

    支持注入自定义时钟函数 ``clock``（默认 ``time.time``），便于单测确定性验证 TTL 过期。
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock: Callable[[], float] = clock or time.time
        self._lock = threading.Lock()
        self._grants: dict[str, ApprovalGrant] = {}

    def _now(self, now: float | None = None) -> float:
        """获取当前时间戳（显式传入 now 时优先采用）。"""
        return float(now) if now is not None else float(self._clock())

    def issue(
        self,
        descriptor: ActionDescriptor,
        *,
        ttl_sec: float | None = None,
        max_uses: int = 1,
        note: str = "",
        now: float | None = None,
        settings: Settings | None = None,
    ) -> ApprovalGrant:
        """
        为指定动作描述签发一条绑定式审批凭证。

        参数：
            descriptor: 已规范化的动作描述（提供 action_digest / workspace_root / task_id / run_id）
            ttl_sec: 有效时长（秒）；缺省读取 ``settings.policy_approval_ttl_sec``
            max_uses: 允许消费次数，默认 1（单次审批）
            note: 审批备注
            now: 可选当前时间戳覆盖
        """
        s = settings or get_settings()
        ttl = float(s.policy_approval_ttl_sec if ttl_sec is None else ttl_sec)
        if ttl <= 0:
            ttl = 0.0
        ts = self._now(now)
        grant = ApprovalGrant(
            grant_id=uuid.uuid4().hex[:16],
            action_digest=descriptor.args_digest,
            workspace_root=descriptor.workspace_root,
            task_id=descriptor.task_id,
            run_id=descriptor.run_id,
            action=descriptor.action,
            category=descriptor.category,
            issued_at=ts,
            expires_at=ts + ttl,
            max_uses=max(1, int(max_uses)),
            used_count=0,
            note=note,
        )
        with self._lock:
            self._grants[grant.grant_id] = grant
        return grant

    def _validate_grant_locked(
        self,
        grant: ApprovalGrant,
        descriptor: ActionDescriptor,
        ts: float,
    ) -> str | None:
        """在持锁状态下逐项校验凭证绑定；通过返回 None，否则返回失效原因码。"""
        if grant.is_expired(ts):
            return "approval_expired"
        if grant.is_exhausted():
            return "approval_exhausted"
        if grant.workspace_root != descriptor.workspace_root:
            return "workspace_mismatch"
        if grant.task_id != descriptor.task_id:
            return "task_mismatch"
        if grant.run_id and descriptor.run_id and grant.run_id != descriptor.run_id:
            return "run_mismatch"
        if grant.action_digest != descriptor.args_digest:
            return "args_digest_mismatch"
        return None

    def check_and_consume(
        self,
        descriptor: ActionDescriptor,
        *,
        grant_id: str | None = None,
        consume: bool = True,
        now: float | None = None,
    ) -> tuple[ApprovalGrant | None, str]:
        """
        核验是否存在与 ``descriptor`` 匹配的有效审批凭证；可选立即消费一次。

        返回 ``(grant, reason)``：
        - 命中且有效：``(grant, "ok")``
        - 未命中或校验失败：``(None, 具体原因码)``
        """
        ts = self._now(now)
        with self._lock:
            if grant_id:
                grant = self._grants.get(grant_id)
                if grant is None:
                    return None, "grant_not_found"
                err = self._validate_grant_locked(grant, descriptor, ts)
                if err is not None:
                    return None, err
                if consume:
                    grant.used_count += 1
                return grant, "ok"

            # 未显式传 grant_id 时，按最近签发顺序寻找完全匹配的凭证
            last_err = "no_matching_grant"
            for grant in reversed(list(self._grants.values())):
                if grant.action != descriptor.action:
                    continue
                err = self._validate_grant_locked(grant, descriptor, ts)
                if err is None:
                    if consume:
                        grant.used_count += 1
                    return grant, "ok"
                last_err = err
            return None, last_err

    def revoke_task(self, task_id: str) -> int:
        """撤销指定任务下的全部审批凭证，返回移除条数。"""
        tid = (task_id or "").strip()
        if not tid:
            return 0
        with self._lock:
            to_del = [gid for gid, g in self._grants.items() if g.task_id == tid]
            for gid in to_del:
                del self._grants[gid]
            return len(to_del)

    def clear(self) -> None:
        """清空全部内存凭证（供测试隔离使用）。"""
        with self._lock:
            self._grants.clear()


_DEFAULT_APPROVAL_STORE = ApprovalStore()


def get_approval_store() -> ApprovalStore:
    """获取进程级默认审批凭证存储实例。"""
    return _DEFAULT_APPROVAL_STORE


# ---------------------------------------------------------------------------
# 四条入口的统一动作描述构造器
# ---------------------------------------------------------------------------


def _describe_mcp_normalized(
    gateway_name: str,
    raw_args: Mapping[str, Any],
    *,
    schema: Mapping[str, Any] | str | None,
) -> tuple[str, ActionCategory, tuple[ActionCategory, ...], dict[str, Any]]:
    """规范化 mcp_call / mcp_call_many / 动态工具的参数并识别其主类别。"""
    if gateway_name == "mcp_call":
        inner = str(raw_args.get("name") or "").strip()
        nested = _parse_json_object(
            raw_args.get("arguments_json")
            if raw_args.get("arguments_json") is not None
            else raw_args.get("arguments")
        )
        norm_args: dict[str, Any] = {"name": inner, "arguments": nested}
        if not inner:
            return (
                "mcp.call",
                ActionCategory.REMOTE_SIDE_EFFECT,
                (ActionCategory.REMOTE_SIDE_EFFECT,),
                norm_args,
            )
        schema_text = _schema_blob(schema)
        blob = _args_text_blob(nested)
        if _looks_readonly_dynamic(inner, schema_text) and not MUTATE_HINT_RE.search(blob):
            return (
                "mcp.call",
                ActionCategory.READ,
                (ActionCategory.READ,),
                norm_args,
            )
        return (
            "mcp.call",
            ActionCategory.REMOTE_SIDE_EFFECT,
            (ActionCategory.REMOTE_SIDE_EFFECT,),
            norm_args,
        )

    if gateway_name == "mcp_call_many":
        raw = raw_args.get("calls_json")
        if raw is None:
            raw = raw_args.get("calls")
        try:
            calls = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            calls = []
        norm_calls: list[dict[str, Any]] = []
        all_readonly = isinstance(calls, list) and len(calls) > 0
        schema_text = _schema_blob(schema)
        if isinstance(calls, list):
            for item in calls[:20]:
                if not isinstance(item, dict):
                    all_readonly = False
                    continue
                inner = str(item.get("name") or "").strip()
                nested = _parse_json_object(
                    item.get("arguments")
                    if item.get("arguments") is not None
                    else item.get("arguments_json")
                )
                norm_calls.append({"name": inner, "arguments": nested})
                blob = _args_text_blob(nested)
                if not (
                    inner
                    and _looks_readonly_dynamic(inner, schema_text)
                    and not MUTATE_HINT_RE.search(blob)
                ):
                    all_readonly = False
        cat = ActionCategory.READ if all_readonly else ActionCategory.REMOTE_SIDE_EFFECT
        return ("mcp.call_many", cat, (cat,), {"calls": norm_calls})

    # 其它未知/动态工具
    schema_text = _schema_blob(schema)
    blob = _args_text_blob(raw_args)
    if _looks_readonly_dynamic(gateway_name, schema_text) and not MUTATE_HINT_RE.search(blob):
        cat = ActionCategory.READ
    else:
        cat = ActionCategory.REMOTE_SIDE_EFFECT
    return (f"dynamic.{gateway_name}", cat, (cat,), dict(raw_args))


def describe_tool_action(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    source: ActionSource = ActionSource.AGENT_TOOL,
    workspace_root: Path | str | None = None,
    task_id: str = "",
    run_id: str = "",
    schema: Mapping[str, Any] | str | None = None,
    strict_workspace_read: bool = False,
    settings: Settings | None = None,
) -> ActionDescriptor:
    """
    将任意工具调用规范化为统一 ``ActionDescriptor``。

    覆盖文件读写、受控 Shell、MCP 网关、控制工具与未知动态工具。
    """
    name = (tool_name or "").strip()
    raw = dict(args or {})
    ws = _normalize_workspace_root(workspace_root, settings=settings)

    if not name:
        return ActionDescriptor(
            action="invalid.empty",
            tool_name="",
            category=ActionCategory.REMOTE_SIDE_EFFECT,
            categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
            source=source,
            args=raw,
            workspace_root=ws,
            task_id=task_id,
            run_id=run_id,
            schema=schema,
            strict_workspace_read=strict_workspace_read,
        )

    if name in FS_READ_TOOLS:
        path = _normalize_rel_path(str(raw.get("path") or ".")) or "."
        norm: dict[str, Any] = {"path": path}
        if name == "grep" and "pattern" in raw:
            norm["pattern"] = str(raw.get("pattern") or "")
        return ActionDescriptor(
            action=f"fs.{name}",
            tool_name=name,
            category=ActionCategory.READ,
            categories=(ActionCategory.READ,),
            source=source,
            args=norm,
            workspace_root=ws,
            target_path=path,
            task_id=task_id,
            run_id=run_id,
            strict_workspace_read=strict_workspace_read,
        )

    if name in READONLY_TOOLS or name in CONTROL_TOOLS:
        return ActionDescriptor(
            action=f"tool.{name}",
            tool_name=name,
            category=ActionCategory.READ,
            categories=(ActionCategory.READ,),
            source=source,
            args=raw,
            workspace_root=ws,
            task_id=task_id,
            run_id=run_id,
            strict_workspace_read=strict_workspace_read,
        )

    if name == "write_file":
        path = _normalize_rel_path(str(raw.get("path") or ""))
        content = raw.get("content")
        return ActionDescriptor(
            action="fs.write",
            tool_name=name,
            category=ActionCategory.WRITE,
            categories=(ActionCategory.WRITE,),
            source=source,
            args={"path": path, "content": content if isinstance(content, str) else str(content or "")},
            workspace_root=ws,
            target_path=path,
            task_id=task_id,
            run_id=run_id,
        )

    if name == "str_replace":
        path = _normalize_rel_path(str(raw.get("path") or ""))
        return ActionDescriptor(
            action="fs.replace",
            tool_name=name,
            category=ActionCategory.WRITE,
            categories=(ActionCategory.WRITE,),
            source=source,
            args={
                "path": path,
                "old": raw.get("old"),
                "new": raw.get("new"),
                "replace_all": bool(raw.get("replace_all", False)),
            },
            workspace_root=ws,
            target_path=path,
            task_id=task_id,
            run_id=run_id,
        )

    if name in SHELL_TOOLS:
        cmd = extract_shell_command(raw)
        cwd = _normalize_rel_path(
            str(raw.get("working_directory") or raw.get("cwd") or ".")
        ) or "."
        net_hit = match_network_shell(cmd)
        if net_hit:
            cat = ActionCategory.NETWORK
            cats = (ActionCategory.EXEC, ActionCategory.NETWORK)
        else:
            cat = ActionCategory.EXEC
            cats = (ActionCategory.EXEC,)
        return ActionDescriptor(
            action="shell.exec",
            tool_name=name,
            category=cat,
            categories=cats,
            source=source,
            args={"command": cmd, "working_directory": cwd},
            workspace_root=ws,
            target_path=cwd,
            command=cmd,
            task_id=task_id,
            run_id=run_id,
        )

    # MCP 网关或未知动态工具
    mcp_source = ActionSource.MCP if name in MCP_MUTATING_TOOLS else source
    action, cat, cats, norm_args = _describe_mcp_normalized(name, raw, schema=schema)
    return ActionDescriptor(
        action=action,
        tool_name=name,
        category=cat,
        categories=cats,
        source=mcp_source,
        args=norm_args,
        workspace_root=ws,
        task_id=task_id,
        run_id=run_id,
        schema=schema,
    )


def describe_workspace_api_action(
    operation: str,
    *,
    path: str = "",
    content: str = "",
    command: str = "",
    working_directory: str = ".",
    workspace_root: Path | str | None = None,
    task_id: str = "",
    run_id: str = "",
    settings: Settings | None = None,
) -> ActionDescriptor:
    """
    将工作区 HTTP API 请求映射为与 Agent 工具语义完全对齐的 ``ActionDescriptor``。

    映射关系：
    - ``tree`` → 等价于 ``list_dir``（且启用 ``strict_workspace_read=True``）
    - ``file_get`` → 等价于 ``read_file``（且启用 ``strict_workspace_read=True``）
    - ``file_put`` → 与 ``write_file`` 共享 ``action="fs.write"`` 及同一 ``args_digest``
    - ``shell`` → 与 ``run_shell`` 共享 ``action="shell.exec"`` 及同一 ``args_digest``
    """
    op = (operation or "").strip().lower()
    if op == "tree":
        return describe_tool_action(
            "list_dir",
            {"path": path or "."},
            source=ActionSource.WORKSPACE_API,
            workspace_root=workspace_root,
            task_id=task_id,
            run_id=run_id,
            strict_workspace_read=True,
            settings=settings,
        )
    if op == "file_get":
        return describe_tool_action(
            "read_file",
            {"path": path},
            source=ActionSource.WORKSPACE_API,
            workspace_root=workspace_root,
            task_id=task_id,
            run_id=run_id,
            strict_workspace_read=True,
            settings=settings,
        )
    if op == "file_put":
        return describe_tool_action(
            "write_file",
            {"path": path, "content": content},
            source=ActionSource.WORKSPACE_API,
            workspace_root=workspace_root,
            task_id=task_id,
            run_id=run_id,
            settings=settings,
        )
    if op == "shell":
        return describe_tool_action(
            "run_shell",
            {"command": command, "working_directory": working_directory or "."},
            source=ActionSource.WORKSPACE_API,
            workspace_root=workspace_root,
            task_id=task_id,
            run_id=run_id,
            settings=settings,
        )
    raise ValueError(f"unsupported workspace api operation: {operation!r}")


def describe_shell_action(
    command: str,
    *,
    working_directory: str = ".",
    source: ActionSource = ActionSource.SHELL,
    workspace_root: Path | str | None = None,
    task_id: str = "",
    run_id: str = "",
    settings: Settings | None = None,
) -> ActionDescriptor:
    """将直接受控 Shell 执行请求构造为统一 ``ActionDescriptor``。"""
    return describe_tool_action(
        "run_shell",
        {"command": command, "working_directory": working_directory or "."},
        source=source,
        workspace_root=workspace_root,
        task_id=task_id,
        run_id=run_id,
        settings=settings,
    )


def describe_mcp_action(
    gateway_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    schema: Mapping[str, Any] | str | None = None,
    workspace_root: Path | str | None = None,
    task_id: str = "",
    run_id: str = "",
    settings: Settings | None = None,
) -> ActionDescriptor:
    """将 MCP 动态工具调用构造为统一 ``ActionDescriptor``。"""
    return describe_tool_action(
        gateway_name,
        args,
        source=ActionSource.MCP,
        workspace_root=workspace_root,
        task_id=task_id,
        run_id=run_id,
        schema=schema,
        settings=settings,
    )


# ---------------------------------------------------------------------------
# 核心统一裁决引擎
# ---------------------------------------------------------------------------


def _base_evaluate(
    descriptor: ActionDescriptor,
    *,
    hitl_enabled: bool,
    trust_workspace_writes: bool,
    trust_workspace_shell: bool,
    network_shell_require_approval: bool,
    settings: Settings,
) -> PolicyResult:
    """在不考虑审批凭证的情况下，根据动作类别与安全边界计算基础策略结论。"""
    digest = descriptor.args_digest
    ws = descriptor.workspace_root
    ws_path = Path(ws)
    name = descriptor.tool_name

    # 工作区 API 的路径沙箱与 Shell 黑名单硬拒即使在 HITL 关闭时也不应被绕过；
    # Agent 工具在 HITL_ENABLED=false 时保留既有旁路行为（回滚/单测开关）。
    if not hitl_enabled and descriptor.source != ActionSource.WORKSPACE_API:
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=descriptor.category,
            categories=descriptor.categories,
            reason="HITL disabled (HITL_ENABLED=false)",
            policy_source="hitl_disabled",
            risk="none",
            action_digest=digest,
            workspace_root=ws,
        )

    if not name or descriptor.action == "invalid.empty":
        return PolicyResult(
            decision=PolicyDecision.DENY,
            category=descriptor.category,
            categories=descriptor.categories,
            reason="empty tool name",
            policy_source="invalid_action",
            risk="blocked",
            action_digest=digest,
            workspace_root=ws,
        )

    # 1. 文件只读三件套（及工作区 API tree / file_get）
    if name in FS_READ_TOOLS:
        path = descriptor.target_path or "."
        try:
            if descriptor.strict_workspace_read:
                resolve_safe(path, root=ws_path, settings=settings)
            else:
                resolve_read_safe(path, root=ws_path, settings=settings)
        except PathSandboxError as exc:
            return PolicyResult(
                decision=PolicyDecision.DENY,
                category=ActionCategory.READ,
                categories=(ActionCategory.READ,),
                reason=f"{name}: {exc}",
                policy_source=(
                    "workspace_api_sandbox"
                    if descriptor.strict_workspace_read
                    else "fs_read_sandbox"
                ),
                risk="blocked",
                action_digest=digest,
                workspace_root=ws,
            )
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=ActionCategory.READ,
            categories=(ActionCategory.READ,),
            reason=f"{name} read path allowed; auto-run (FS-SCOPE A)",
            policy_source=(
                "workspace_api_read"
                if descriptor.strict_workspace_read
                else "fs_read_scope"
            ),
            risk="none",
            action_digest=digest,
            workspace_root=ws,
        )

    # 2. 恒只读工具与本地控制工具
    if name in READONLY_TOOLS or name in CONTROL_TOOLS:
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=ActionCategory.READ,
            categories=(ActionCategory.READ,),
            reason=f"{name} is read-only or control; auto-run",
            policy_source="readonly_control_tool",
            risk="none",
            action_digest=digest,
            workspace_root=ws,
        )

    # 3. 写文件（write_file / str_replace / PUT /workspace/file）
    if name in WRITE_TOOLS:
        path = (descriptor.target_path or "").strip()
        if not path:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=ActionCategory.WRITE,
                categories=(ActionCategory.WRITE,),
                reason=f"write tool {name}: empty path requires approval",
                policy_source="write_empty_path",
                risk="write",
                action_digest=digest,
                workspace_root=ws,
            )
        if not trust_workspace_writes:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=ActionCategory.WRITE,
                categories=(ActionCategory.WRITE,),
                reason=f"write tool {name} requires approval"
                + (f" (path={path})" if path else ""),
                policy_source="write_require_approval",
                risk="write",
                action_digest=digest,
                workspace_root=ws,
            )
        try:
            resolve_safe(path, root=ws_path, settings=settings)
        except PathSandboxError as exc:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=ActionCategory.WRITE,
                categories=(ActionCategory.WRITE,),
                reason=(
                    f"write tool {name}: path outside workspace requires approval "
                    f"(path={path}; {exc})"
                ),
                policy_source="write_path_escape",
                risk="write",
                action_digest=digest,
                workspace_root=ws,
            )
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=ActionCategory.WRITE,
            categories=(ActionCategory.WRITE,),
            reason=(
                f"write tool {name}: path inside WORKSPACE_ROOT; "
                "trusted auto-run (HITL_TRUST_WORKSPACE_WRITES)"
                + (f" (path={path})" if path else "")
            ),
            policy_source="workspace_trust_write",
            risk="write",
            action_digest=digest,
            workspace_root=ws,
        )

    # 4. 受控 Shell（run_shell / POST /workspace/shell）
    if name in SHELL_TOOLS:
        command = descriptor.command
        hit = match_shell_blacklist(command)
        if hit:
            return PolicyResult(
                decision=PolicyDecision.DENY,
                category=descriptor.category,
                categories=descriptor.categories,
                reason=hit,
                policy_source="shell_blacklist",
                risk="blocked",
                action_digest=digest,
                workspace_root=ws,
            )

        cwd = (descriptor.target_path or ".").strip() or "."
        # 显式网络命令：独立于本地 shell 信任，默认要求人工审批
        if ActionCategory.NETWORK in descriptor.categories and network_shell_require_approval:
            net_rule = match_network_shell(command) or "network"
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=ActionCategory.NETWORK,
                categories=descriptor.categories,
                reason=(
                    f"run_shell: network command requires approval ({net_rule})"
                    + (f": {command[:120]}" if command else "")
                ),
                policy_source="network_shell_guard",
                risk="network",
                action_digest=digest,
                workspace_root=ws,
            )

        if not trust_workspace_shell:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=descriptor.category,
                categories=descriptor.categories,
                reason="run_shell requires approval"
                + (f": {command[:120]}" if command else ""),
                policy_source="shell_require_approval",
                risk="shell",
                action_digest=digest,
                workspace_root=ws,
            )

        try:
            resolve_safe(cwd, root=ws_path, settings=settings)
        except PathSandboxError as exc:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=descriptor.category,
                categories=descriptor.categories,
                reason=(
                    "run_shell: working_directory outside workspace requires approval "
                    f"(cwd={cwd}; {exc})"
                ),
                policy_source="shell_cwd_escape",
                risk="shell",
                action_digest=digest,
                workspace_root=ws,
            )

        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=descriptor.category,
            categories=descriptor.categories,
            reason=(
                "run_shell: cwd inside WORKSPACE_ROOT; "
                "trusted auto-run (HITL_TRUST_WORKSPACE_SHELL)"
                + (f" (cwd={cwd})" if cwd else "")
                + (f": {command[:80]}" if command else "")
            ),
            policy_source="workspace_trust_shell",
            risk="shell",
            action_digest=digest,
            workspace_root=ws,
        )

    # 5. MCP 网关与未知动态工具
    return _evaluate_mcp_or_dynamic(descriptor)


def _evaluate_single_dynamic(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    schema: Mapping[str, Any] | str | None,
    digest: str,
    ws: str,
) -> PolicyResult:
    """判定单笔 MCP 或未知动态工具调用。"""
    name = (tool_name or "").strip() or "(unnamed)"
    blob = _args_text_blob(args)
    hit = match_shell_blacklist(blob)
    if hit:
        return PolicyResult(
            decision=PolicyDecision.DENY,
            category=ActionCategory.REMOTE_SIDE_EFFECT,
            categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
            reason=f"{name}: {hit}",
            policy_source="mcp_arg_blacklist",
            risk="blocked",
            action_digest=digest,
            workspace_root=ws,
        )

    schema_text = _schema_blob(schema)
    combined = f"{name}\n{schema_text}\n{blob}".lower()

    if _looks_readonly_dynamic(name, schema_text) and not MUTATE_HINT_RE.search(blob):
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=ActionCategory.READ,
            categories=(ActionCategory.READ,),
            reason=f"{name} looks read-only by name/schema; auto-run",
            policy_source="mcp_readonly_heuristic",
            risk="none",
            action_digest=digest,
            workspace_root=ws,
        )

    if MUTATE_HINT_RE.search(combined):
        return PolicyResult(
            decision=PolicyDecision.ASK,
            category=ActionCategory.REMOTE_SIDE_EFFECT,
            categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
            reason=f"{name} may mutate/execute; requires approval",
            policy_source="mcp_mutate_heuristic",
            risk="mcp",
            action_digest=digest,
            workspace_root=ws,
        )

    return PolicyResult(
        decision=PolicyDecision.ASK,
        category=ActionCategory.REMOTE_SIDE_EFFECT,
        categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
        reason=f"{name}: dynamic/MCP default requires approval",
        policy_source="mcp_remote_default",
        risk="mcp",
        action_digest=digest,
        workspace_root=ws,
    )


def _evaluate_mcp_or_dynamic(descriptor: ActionDescriptor) -> PolicyResult:
    """判定 mcp_call / mcp_call_many / 动态未知工具，批调用按最严原则合并。"""
    name = descriptor.tool_name
    digest = descriptor.args_digest
    ws = descriptor.workspace_root

    if name == "mcp_call_many":
        calls = descriptor.args.get("calls")
        if not isinstance(calls, list) or not calls:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=ActionCategory.REMOTE_SIDE_EFFECT,
                categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
                reason="mcp_call_many: empty/invalid calls; require approval",
                policy_source="mcp_batch_empty",
                risk="mcp",
                action_digest=digest,
                workspace_root=ws,
            )
        worst = PolicyDecision.ALLOW
        reasons: list[str] = []
        for item in calls[:20]:
            if not isinstance(item, dict):
                continue
            inner = str(item.get("name") or "")
            nested = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
            res = _evaluate_single_dynamic(
                inner, nested, schema=descriptor.schema, digest=digest, ws=ws
            )
            # 保持与旧 reason 兼容（allow_auto / need_approve）
            legacy_tag = (
                "allow_auto"
                if res.decision == PolicyDecision.ALLOW
                else ("need_approve" if res.decision == PolicyDecision.ASK else "hard_deny")
            )
            reasons.append(f"{inner}:{legacy_tag}")
            if res.decision == PolicyDecision.DENY:
                return res
            if res.decision == PolicyDecision.ASK:
                worst = PolicyDecision.ASK
        if worst == PolicyDecision.ALLOW:
            return PolicyResult(
                decision=PolicyDecision.ALLOW,
                category=ActionCategory.READ,
                categories=(ActionCategory.READ,),
                reason="mcp_call_many: all look read-only",
                policy_source="mcp_readonly_heuristic",
                risk="none",
                action_digest=digest,
                workspace_root=ws,
            )
        return PolicyResult(
            decision=PolicyDecision.ASK,
            category=ActionCategory.REMOTE_SIDE_EFFECT,
            categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
            reason="mcp_call_many requires approval (" + ", ".join(reasons[:5]) + ")",
            policy_source="mcp_batch_require_approval",
            risk="mcp",
            action_digest=digest,
            workspace_root=ws,
        )

    if name == "mcp_call":
        inner = str(descriptor.args.get("name") or "").strip()
        nested = (
            descriptor.args.get("arguments")
            if isinstance(descriptor.args.get("arguments"), dict)
            else {}
        )
        if not inner:
            return PolicyResult(
                decision=PolicyDecision.ASK,
                category=ActionCategory.REMOTE_SIDE_EFFECT,
                categories=(ActionCategory.REMOTE_SIDE_EFFECT,),
                reason="mcp_call missing inner tool name; require approval",
                policy_source="mcp_missing_target",
                risk="mcp",
                action_digest=digest,
                workspace_root=ws,
            )
        return _evaluate_single_dynamic(
            inner, nested, schema=descriptor.schema, digest=digest, ws=ws
        )

    return _evaluate_single_dynamic(
        name, descriptor.args, schema=descriptor.schema, digest=digest, ws=ws
    )


def evaluate_action(
    descriptor: ActionDescriptor,
    *,
    settings: Settings | None = None,
    hitl_enabled: bool | None = None,
    trust_workspace_writes: bool | None = None,
    trust_workspace_shell: bool | None = None,
    network_shell_require_approval: bool | None = None,
    approval_store: ApprovalStore | None = None,
    grant_id: str | None = None,
    consume_grant: bool = True,
    now: float | None = None,
) -> PolicyResult:
    """
    统一授权裁决主入口。

    流程：
    1. 先计算基础策略结论（``allow`` / ``ask`` / ``deny``）。
    2. ``deny`` 永远优先生效，审批凭证不可绕过硬拒绝。
    3. ``ask`` 时，如提供 ``approval_store``（或显式 ``grant_id``），核验绑定凭证：
       参数摘要、工作区、任务归属、有效期与使用次数全部匹配才放行，
       否则仍返回 ``ask`` 并在 reason 中注明未命中/失效原因。
    """
    s = settings or get_settings()
    if hitl_enabled is not None:
        enabled = bool(hitl_enabled)
    elif settings is not None:
        enabled = bool(s.hitl_enabled)
    else:
        # 未传 settings 且未显式关闭时，纯策略评估默认启用，避免受本机 .env 污染
        enabled = True
    tw = (
        bool(s.hitl_trust_workspace_writes)
        if trust_workspace_writes is None
        else bool(trust_workspace_writes)
    )
    ts = (
        bool(s.hitl_trust_workspace_shell)
        if trust_workspace_shell is None
        else bool(trust_workspace_shell)
    )
    net_ask = (
        bool(getattr(s, "policy_network_shell_require_approval", True))
        if network_shell_require_approval is None
        else bool(network_shell_require_approval)
    )

    base = _base_evaluate(
        descriptor,
        hitl_enabled=enabled,
        trust_workspace_writes=tw,
        trust_workspace_shell=ts,
        network_shell_require_approval=net_ask,
        settings=s,
    )

    if base.decision != PolicyDecision.ASK:
        return base

    store = approval_store
    if store is None and grant_id:
        store = get_approval_store()
    if store is None:
        return base

    grant, status = store.check_and_consume(
        descriptor,
        grant_id=grant_id,
        consume=consume_grant,
        now=now,
    )
    if grant is not None:
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            category=base.category,
            categories=base.categories,
            reason=f"approved by bound grant {grant.grant_id} ({base.reason})",
            policy_source=f"approval_grant:{grant.grant_id}",
            risk=base.risk,
            action_digest=base.action_digest,
            workspace_root=base.workspace_root,
            grant_id=grant.grant_id,
        )

    # 凭证失效或参数/工作区/任务不匹配：保持 ASK，明确说明需要重新判断
    if status and status != "no_matching_grant":
        return PolicyResult(
            decision=PolicyDecision.ASK,
            category=base.category,
            categories=base.categories,
            reason=f"{base.reason} [re-approval required: {status}]",
            policy_source=f"{base.policy_source}:{status}",
            risk=base.risk,
            action_digest=base.action_digest,
            workspace_root=base.workspace_root,
        )
    return base
