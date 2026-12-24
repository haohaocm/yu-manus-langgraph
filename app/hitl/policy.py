"""
CA-6 S1：HITL 策略引擎（纯规则，不调用大模型）。

==============================================================================
为什么先有 policy，而不是一上来写 interrupt？
------------------------------------------------------------------------------
HITL 编程可以想成两段：

1) **判定（本文件）**：这个 tool_call 危险吗？要不要停下来问人？
2) **闸门（S3）**：若要问人，就用 LangGraph ``interrupt`` 把图挂起；
   人点批准后再真正执行写盘/shell。

先把 (1) 做成可单测的纯函数，后面接 (2) 时不会把「什么算危险」
和「怎么暂停图」缠在一起——这也是 Cursor / 大厂 Agent 常见拆法：
规则闸 + 人机确认 UI，而不是让模型自己说「我危险吗」。

三种结论（``HitlDecision``）：
- ``allow_auto``：直接执行（只读工具等）
- ``need_approve``：必须人工确认后才执行（写文件、普通 shell）
- ``hard_deny``：连审批页都不给，直接拒绝（毁灭性命令）

S0 拍板（摘要）：写文件默认要批；shell 黑名单硬拒、其余要批；只读自动。
后续：``HITL_TRUST_WORKSPACE_WRITES`` 开启时，工作根内写盘可 allow_auto；
路径出逃则 need_approve（人批后执行层沙箱仍可能拒绝根外写出）。
``HITL_TRUST_WORKSPACE_SHELL`` 开启时，工作根内 cwd 的 run_shell 可 allow_auto；
黑名单仍 hard_deny；cwd 出逃仍 need_approve。
==============================================================================
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from app.tools.path_sandbox import PathSandboxError, resolve_read_safe, resolve_safe


class HitlDecision(str, Enum):
    """单次 tool_call 的策略结论（字符串枚举，便于 JSON/SSE 序列化）。"""

    ALLOW_AUTO = "allow_auto"
    NEED_APPROVE = "need_approve"
    HARD_DENY = "hard_deny"


@dataclass(frozen=True)
class HitlVerdict:
    """
    策略引擎的完整输出。

    - decision：三选一结论
    - reason：给人/给日志看的短说明（拒绝时也应回喂模型）
    - risk：粗分风险标签，方便前端着色（write / shell / blocked / none）
    """

    decision: HitlDecision
    reason: str
    risk: str = "none"


# ---------------------------------------------------------------------------
# 工具名集合：按「意图」分组，而不是按实现文件
# ---------------------------------------------------------------------------

# 只读：不改磁盘、不跑任意命令 → 自动放行（路径三件套另走敏感硬拒）
_READONLY_TOOLS = frozenset(
    {
        "workspace_info",
        "semantic_search",
        "explore_codebase",
        "mcp_list_tools",
        "mcp_tool_schema",
    }
)
_FS_READ_TOOLS = frozenset({"read_file", "list_dir", "grep"})

# 写盘：一律人工确认（S0）
_WRITE_TOOLS = frozenset({"write_file", "str_replace"})

# 终端：默认要批；命中黑名单则硬拒
_SHELL_TOOLS = frozenset({"run_shell"})

# 本地小工具 / 结束：不涉及用户工程破坏 → 自动
_CONTROL_TOOLS = frozenset({"terminate", "add", "echo"})

# MCP 动态调用：MVP 一律要批（远程副作用未知；比误放行更安全）
_MCP_MUTATING_TOOLS = frozenset({"mcp_call", "mcp_call_many"})


# ---------------------------------------------------------------------------
# shell 黑名单：子串/正则命中即 hard_deny
# 说明：这是「故意简化」的启发式，防不住所有绕过；目标是挡住常见误操作。
# ---------------------------------------------------------------------------

# 不区分大小写的子串（命令行里出现即拒）
_SHELL_DENY_SUBSTRINGS: tuple[str, ...] = (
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

# 额外正则（例如重定向写敏感路径）
_SHELL_DENY_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(r">\s*/etc/", re.I),
    re.compile(r">\s*/boot/", re.I),
    re.compile(r"chmod\s+-R\s+777\s+/", re.I),
)


def _shell_command_text(args: Mapping[str, Any] | None) -> str:
    """从 run_shell 参数里取出命令字符串（兼容 command / cmd 字段名）。"""
    if not args:
        return ""
    for key in ("command", "cmd", "shell"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def match_shell_blacklist(command: str) -> str | None:
    """
    若命令命中黑名单，返回命中说明；否则 None。

    供 HITL 策略与 ``POST /workspace/shell`` 共用，避免人点命令绕过硬拒。
    """
    if not command:
        return None
    lowered = command.lower()
    for frag in _SHELL_DENY_SUBSTRINGS:
        if frag.lower() in lowered:
            return f"shell blacklist hit: contains {frag!r}"
    for pat in _SHELL_DENY_REGEXES:
        if pat.search(command):
            return f"shell blacklist hit: pattern {pat.pattern!r}"
    return None


def _match_shell_blacklist(command: str) -> str | None:
    """内部别名：与 ``match_shell_blacklist`` 相同。"""
    return match_shell_blacklist(command)


# 动态/MCP：名称或说明书像只读 → 可 allow_auto（D0-B）
_READONLY_NAME_RE = re.compile(
    r"(^|[_\-.])(list|get|read|fetch|query|search|describe|schema|catalog)([_\-.]|$)",
    re.I,
)
# 动态工具参数/说明书像写删执行 → 至少要批
_MUTATE_HINT_RE = re.compile(
    r"\b(delete|remove|unlink|drop|write|update|put|post|patch|exec|execute|"
    r"command|shell|run|upload|send|create|mkdir|rmdir|chmod|chown)\b",
    re.I,
)


def _schema_blob(schema: Mapping[str, Any] | str | None) -> str:
    """把可选 schema（dict 或 JSON 字符串）收成小写文本供启发式。"""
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
    """把参数值拼成文本，便于黑名单/关键词扫描。"""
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


def _parse_json_object(raw: Any) -> dict[str, Any]:
    """解析 JSON 对象字符串；失败返回空 dict。"""
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return dict(data) if isinstance(data, dict) else {}


def _looks_readonly_dynamic(tool_name: str, schema_text: str) -> bool:
    """动态工具名/说明书是否像只读 list/get/read/schema。"""
    name = (tool_name or "").strip()
    if name in _READONLY_TOOLS:
        return True
    if _READONLY_NAME_RE.search(name.replace(" ", "_")):
        return True
    if schema_text and _READONLY_NAME_RE.search(schema_text.replace(" ", "_")):
        # 说明书像只读，且无明显写删词
        if not _MUTATE_HINT_RE.search(schema_text):
            return True
    return False


def _classify_by_args_and_schema(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    schema: Mapping[str, Any] | str | None = None,
    default_risk: str = "mcp",
) -> HitlVerdict:
    """
    对动态/MCP 类调用：先扫参数黑名单，再按 schema/名称启发式分级。

    默认偏严：看不出只读 → need_approve。
    """
    name = (tool_name or "").strip() or "(unnamed)"
    blob = _args_text_blob(args)
    # 参数里嵌了毁灭性命令串 → 硬拒（与 shell 黑名单对齐）
    hit = _match_shell_blacklist(blob)
    if hit:
        return HitlVerdict(
            decision=HitlDecision.HARD_DENY,
            reason=f"{name}: {hit}",
            risk="blocked",
        )

    schema_text = _schema_blob(schema)
    combined = f"{name}\n{schema_text}\n{blob}".lower()

    if _looks_readonly_dynamic(name, schema_text) and not _MUTATE_HINT_RE.search(blob):
        return HitlVerdict(
            decision=HitlDecision.ALLOW_AUTO,
            reason=f"{name} looks read-only by name/schema; auto-run",
            risk="none",
        )

    if _MUTATE_HINT_RE.search(combined):
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason=f"{name} may mutate/execute; requires approval",
            risk=default_risk,
        )

    return HitlVerdict(
        decision=HitlDecision.NEED_APPROVE,
        reason=f"{name}: dynamic/MCP default requires approval",
        risk=default_risk,
    )


def looks_readonly_mcp_call(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    schema: Mapping[str, Any] | str | None = None,
) -> bool:
    """
    单笔 MCP 调用是否像只读（与 HITL 动态分级同一套启发式，ALLOW_AUTO 即只读）。

    供 ``mcp_call_many`` 分段并发（MCP-PAR T0）使用：只读的可并发，其余一律当写、按原顺序单独执行。
    看不出只读 → False（偏严）。
    """
    verdict = _classify_by_args_and_schema(tool_name, args or {}, schema=schema, default_risk="mcp")
    return verdict.decision == HitlDecision.ALLOW_AUTO


def _classify_mcp_gateway(
    gateway_name: str,
    args: Mapping[str, Any],
    *,
    schema: Mapping[str, Any] | str | None = None,
) -> HitlVerdict:
    """
    mcp_call / mcp_call_many：结合内层工具名与 arguments 再分级。

    - mcp_call: args.name + arguments_json
    - mcp_call_many: 任一条危险则整体取最严（hard_deny > need_approve > allow）
    """
    if gateway_name == "mcp_call_many":
        raw = args.get("calls_json") or args.get("calls") or "[]"
        try:
            calls = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            calls = []
        if not isinstance(calls, list) or not calls:
            return HitlVerdict(
                decision=HitlDecision.NEED_APPROVE,
                reason="mcp_call_many: empty/invalid calls; require approval",
                risk="mcp",
            )
        worst = HitlDecision.ALLOW_AUTO
        reasons: list[str] = []
        for item in calls[:20]:
            if not isinstance(item, dict):
                continue
            inner = str(item.get("name") or "")
            nested = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
            v = _classify_by_args_and_schema(inner, nested, schema=schema, default_risk="mcp")
            reasons.append(f"{inner}:{v.decision.value}")
            if v.decision == HitlDecision.HARD_DENY:
                return HitlVerdict(
                    decision=HitlDecision.HARD_DENY,
                    reason=v.reason,
                    risk="blocked",
                )
            if v.decision == HitlDecision.NEED_APPROVE:
                worst = HitlDecision.NEED_APPROVE
        if worst == HitlDecision.ALLOW_AUTO:
            return HitlVerdict(
                decision=HitlDecision.ALLOW_AUTO,
                reason="mcp_call_many: all look read-only",
                risk="none",
            )
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason="mcp_call_many requires approval (" + ", ".join(reasons[:5]) + ")",
            risk="mcp",
        )

    # mcp_call
    inner = str(args.get("name") or "").strip()
    nested = _parse_json_object(args.get("arguments_json") or args.get("arguments"))
    if not inner:
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason="mcp_call missing inner tool name; require approval",
            risk="mcp",
        )
    return _classify_by_args_and_schema(inner, nested, schema=schema, default_risk="mcp")


def _classify_fs_read_tool(
    tool_name: str,
    path: str,
    *,
    workspace_root: Path | None = None,
) -> HitlVerdict:
    """
    FS-SCOPE T2 方案 A：只读路径工具。

    根内/根外普通路径 ``allow_auto``；敏感黑名单或非法路径 ``hard_deny``。
    不因「工作根外」要求人工批准。
    """
    try:
        resolve_read_safe(path or ".", root=workspace_root)
    except PathSandboxError as exc:
        return HitlVerdict(
            decision=HitlDecision.HARD_DENY,
            reason=f"{tool_name}: {exc}",
            risk="blocked",
        )
    return HitlVerdict(
        decision=HitlDecision.ALLOW_AUTO,
        reason=f"{tool_name} read path allowed; auto-run (FS-SCOPE A)",
        risk="none",
    )


def _classify_write_tool(
    tool_name: str,
    path: str,
    *,
    trust_workspace_writes: bool,
    workspace_root: Path | None = None,
) -> HitlVerdict:
    """
    判定写盘工具：信任开关开且路径在工作根内 → 免批；否则要批（含路径出逃）。

    出逃走 need_approve 而非 hard_deny：给人看清越界意图；真正写出仍受 path_sandbox 约束。
    """
    path = (path or "").strip()
    if not trust_workspace_writes:
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason=f"write tool {tool_name} requires approval"
            + (f" (path={path})" if path else ""),
            risk="write",
        )
    if not path:
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason=f"write tool {tool_name}: empty path requires approval",
            risk="write",
        )
    try:
        resolve_safe(path, root=workspace_root)
    except PathSandboxError as exc:
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason=(
                f"write tool {tool_name}: path outside workspace requires approval "
                f"(path={path}; {exc})"
            ),
            risk="write",
        )
    return HitlVerdict(
        decision=HitlDecision.ALLOW_AUTO,
        reason=(
            f"write tool {tool_name}: path inside WORKSPACE_ROOT; "
            "trusted auto-run (HITL_TRUST_WORKSPACE_WRITES)"
            + (f" (path={path})" if path else "")
        ),
        risk="write",
    )


def _classify_shell_tool(
    args: Mapping[str, Any],
    *,
    trust_workspace_shell: bool,
    workspace_root: Path | None = None,
) -> HitlVerdict:
    """
    判定 run_shell：先黑名单硬拒；信任开且 cwd 在工作根内 → 免批；否则要批。

    cwd 取 ``working_directory``，缺省 ``.``（与工具默认一致）。
    """
    command = _shell_command_text(args)
    hit = _match_shell_blacklist(command)
    if hit:
        return HitlVerdict(
            decision=HitlDecision.HARD_DENY,
            reason=hit,
            risk="blocked",
        )

    cwd = str(args.get("working_directory") or args.get("cwd") or ".").strip() or "."

    if not trust_workspace_shell:
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason="run_shell requires approval"
            + (f": {command[:120]}" if command else ""),
            risk="shell",
        )

    try:
        resolve_safe(cwd, root=workspace_root)
    except PathSandboxError as exc:
        return HitlVerdict(
            decision=HitlDecision.NEED_APPROVE,
            reason=(
                "run_shell: working_directory outside workspace requires approval "
                f"(cwd={cwd}; {exc})"
            ),
            risk="shell",
        )

    return HitlVerdict(
        decision=HitlDecision.ALLOW_AUTO,
        reason=(
            "run_shell: cwd inside WORKSPACE_ROOT; "
            "trusted auto-run (HITL_TRUST_WORKSPACE_SHELL)"
            + (f" (cwd={cwd})" if cwd else "")
            + (f": {command[:80]}" if command else "")
        ),
        risk="shell",
    )


def classify_tool_call(
    tool_name: str,
    args: Mapping[str, Any] | None = None,
    *,
    hitl_enabled: bool = True,
    hitl_trust_workspace_writes: bool = True,
    hitl_trust_workspace_shell: bool = True,
    workspace_root: Path | None = None,
    schema: Mapping[str, Any] | str | None = None,
) -> HitlVerdict:
    """
    判定一次工具调用是否自动执行、需要人工批准、或硬拒绝。

    参数：
        tool_name: 模型要调用的工具名（如 ``write_file``）
        args: 工具参数字典（shell 需要读 ``command``；写文件看 ``path``）
        hitl_enabled: 总开关；False 时全部视为 ``allow_auto``（方便单测/回滚）
        hitl_trust_workspace_writes: True 时工作根内写盘免批；出逃仍 need_approve
        hitl_trust_workspace_shell: True 时工作根内 cwd 的 shell 免批；黑名单仍硬拒
        workspace_root: 可选，单测注入工作根；默认走配置解析
        schema: 可选工具说明书（MCP schema / 描述），供动态分级（HITL-DYN D1）

    返回：
        HitlVerdict（decision + reason + risk）

    副作用：无（判定本身不写盘）。真正的 interrupt / 写盘在闸门层。
    """
    name = (tool_name or "").strip()
    args = args or {}

    # 总开关关闭：整条 HITL 旁路，行为回到 CA-5 前「直接执行」
    if not hitl_enabled:
        return HitlVerdict(
            decision=HitlDecision.ALLOW_AUTO,
            reason="HITL disabled (HITL_ENABLED=false)",
            risk="none",
        )

    if not name:
        return HitlVerdict(
            decision=HitlDecision.HARD_DENY,
            reason="empty tool name",
            risk="blocked",
        )

    # --- 路径只读三件套：方案 A，普通路径自动；敏感/非法路径硬拒 ---
    if name in _FS_READ_TOOLS:
        return _classify_fs_read_tool(
            name,
            str(args.get("path") or "."),
            workspace_root=workspace_root,
        )

    # --- 只读 / 控制类：自动 ---
    if name in _READONLY_TOOLS or name in _CONTROL_TOOLS:
        return HitlVerdict(
            decision=HitlDecision.ALLOW_AUTO,
            reason=f"{name} is read-only or control; auto-run",
            risk="none",
        )

    # --- 写文件：工作根信任免批，否则（含出逃）要批 ---
    if name in _WRITE_TOOLS:
        return _classify_write_tool(
            name,
            str(args.get("path") or ""),
            trust_workspace_writes=hitl_trust_workspace_writes,
            workspace_root=workspace_root,
        )

    # --- shell：黑名单硬拒；根内 cwd 可信任免批 ---
    if name in _SHELL_TOOLS:
        return _classify_shell_tool(
            args,
            trust_workspace_shell=hitl_trust_workspace_shell,
            workspace_root=workspace_root,
        )

    # --- MCP 网关：结合内层名 + arguments + 可选 schema ---
    if name in _MCP_MUTATING_TOOLS:
        return _classify_mcp_gateway(name, args, schema=schema)

    # --- 未知/动态工具：args + schema 启发式（默认要批） ---
    return _classify_by_args_and_schema(name, args, schema=schema, default_risk="mcp")
