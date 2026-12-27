"""
S0-T3 VERIFY-PROOF：工具层结构化改动与验证证据（绑定工作区内容版本）。

- 为文件工具（write_file / str_replace）、Shell（run_shell）、MCP（mcp_call / mcp_call_many 等）
  生成统一的结构化证据字典，挂在 ``ToolMessage.additional_kwargs["tool_proof"]``。
- 包含：改动文件清单（``changed_files``）、逐文件摘要（``file_digests``）、整工作区内容摘要
  （``content_digest``）、是否可能产生未知改动（``unknown_mutation``）、检查范围
  （``check_scope``：full / partial / manual / none）、命令（``command``）、退出码
  （``exit_code``）、零用例标记（``zero_tests``）。
- 不修改 ``ToolMessage.content`` 原有文本，确保旧单测、模型阅读与 RBE-STALE 指纹完全兼容。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from langchain_core.messages import AIMessage, ToolMessage

from app.evaluation.evaluate import _parse_exit_code
from app.tools.file_fingerprint import fingerprint_file, parse_sha_field
from app.tools.mcp_dynamic import looks_readonly_mcp_call

PROOF_KWARG_KEY = "tool_proof"

# 拍工作区内容摘要时跳过的目录与备份后缀，避免把缓存/日志误算成代码改动
_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        ".idea",
        ".vscode",
    }
)
_IGNORED_REL_PREFIXES = (
    "artifacts/event_logs/",
    "artifacts/checkpoints/",
    "artifacts/search_index/",
    "artifacts/review/",
)
_IGNORED_FILES = frozenset({".coverage", ".DS_Store", "Thumbs.db"})
_IGNORED_SUFFIXES = (".ca1.bak", ".pyc", ".pyo")

_WRITE_TOOLS = frozenset({"write_file", "str_replace"})
_MCP_READONLY_META_TOOLS = frozenset({"mcp_list_tools", "mcp_tool_schema"})
_OK_PATH_RE = re.compile(r"^ok\s+path=(\S+)", re.IGNORECASE)
_COMMAND_FIELD_RE = re.compile(r"command=(['\"])(.*)", re.IGNORECASE)
_TEST_CMD_RE = re.compile(r"pytest|unittest|npm\s+test|cargo\s+test", re.IGNORECASE)
_RUN_CODE_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:python[\d.]*|py|pytest|node|npm|go|cargo|java|mvn|gradle)\b",
    re.IGNORECASE,
)
_ZERO_TESTS_RE = re.compile(
    r"\bRan\s+0\s+tests?\b|\bno\s+tests?\s+ran\b|\bcollected\s+0\s+items?\b|\b0\s+tests?\s+collected\b",
    re.IGNORECASE,
)
# 识别局部测试：显式节点（::）、筛选参数（-k / -m）、或具体单个测试文件（*.py / *.js / *.ts）
_PARTIAL_TEST_RE = re.compile(
    r"::|(?:^|\s)-(?:k|m)\s+\S|(?:^|\s)[^\s'\"]*test[^\s'\"]*\.(?:py|js|ts|tsx)\b|(?:^|\s)[^\s'\"]*_test\.(?:py|go)\b",
    re.IGNORECASE,
)


def _should_skip_rel(rel: str) -> bool:
    """判断相对路径是否属于缓存、日志或备份文件，不纳入工作区代码内容摘要。"""
    parts = rel.split("/")
    if any(p in _IGNORED_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    if name in _IGNORED_FILES or name.startswith(".coverage."):
        return True
    if any(rel.startswith(prefix) for prefix in _IGNORED_REL_PREFIXES):
        return True
    if rel.endswith(_IGNORED_SUFFIXES):
        return True
    return False


def snapshot_workspace_digests(
    workspace_root: Path | None,
    *,
    max_files: int = 2000,
) -> dict[str, str]:
    """
    计算工作区内非缓存文件的逐文件 sha256 前 12 位摘要：``{posix_rel_path: sha12}``。

    使用 ``os.walk`` 在目录层原地剪枝跳过 ``.git`` / ``.venv`` / ``node_modules`` /
    ``__pycache__`` / ``.pytest_cache`` 等目录，避免大仓库耗时；
    工作区不存在时返回空字典；单文件读取失败直接跳过。
    """
    if workspace_root is None:
        return {}
    base = workspace_root.resolve()
    if not base.is_dir():
        return {}
    digests: dict[str, str] = {}
    count = 0
    for dirpath, dirnames, filenames in os.walk(base):
        rel_dir = Path(dirpath).relative_to(base).as_posix()
        prefix = "" if rel_dir == "." else f"{rel_dir}/"
        # 原地剪枝忽略目录，避免进入 .venv / .git / node_modules / artifacts 日志目录
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _IGNORED_DIRS
            and not any(f"{prefix}{d}/".startswith(p) for p in _IGNORED_REL_PREFIXES)
        )
        for fname in sorted(filenames):
            rel = f"{prefix}{fname}"
            if _should_skip_rel(rel):
                continue
            sha = fingerprint_file(Path(dirpath) / fname)
            if sha is None:
                continue
            digests[rel] = sha
            count += 1
            if count >= max_files:
                return digests
    return digests


def workspace_digest(digests: Mapping[str, str]) -> str:
    """将逐文件摘要映射折叠为单个 16 位整工作区内容摘要（按路径排序确保确定性）。"""
    h = hashlib.sha256()
    for rel in sorted(digests.keys()):
        h.update(rel.encode("utf-8"))
        h.update(b"=")
        h.update(str(digests[rel]).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()[:16]


def diff_workspace_digests(
    before: Mapping[str, str],
    after: Mapping[str, str],
) -> tuple[list[str], dict[str, str]]:
    """
    比对工具执行前后的工作区文件摘要，返回 ``(改动路径列表, 逐文件最新摘要)``。

    新增或修改的文件记最新 sha，被删除的文件记 ``"deleted"``。
    """
    changed: list[str] = []
    file_digests: dict[str, str] = {}
    for rel in sorted(set(before.keys()) | set(after.keys())):
        old_sha = before.get(rel)
        new_sha = after.get(rel)
        if old_sha != new_sha:
            changed.append(rel)
            file_digests[rel] = new_sha if new_sha is not None else "deleted"
    return changed, file_digests


def extract_shell_command(text: str) -> str:
    """从 ``run_shell`` 结果首行提取规范化命令文本（去除首尾引号与多余空白）。"""
    head = text.strip().splitlines()[0] if text and text.strip() else ""
    m = _COMMAND_FIELD_RE.search(head)
    if not m:
        return head.strip()
    quote = m.group(1)
    cmd = m.group(2).strip()
    if cmd.endswith(quote):
        cmd = cmd[:-1]
    return " ".join(cmd.split())


def is_zero_tests_output(text: str) -> bool:
    """判断测试输出是否表示实际执行了 0 个测试用例。"""
    return bool(_ZERO_TESTS_RE.search(text or ""))


def classify_check_scope(command: str, output_text: str = "") -> str:
    """
    识别一次命令执行的检查范围：

    - ``"full"``：全量测试命令（如 ``pytest``、``python -m pytest -q``、``npm test``）；
    - ``"partial"``：局部测试命令（测试命令之后含 ``-k`` / ``-m`` / ``::`` / 具体单个测试文件）；
    - ``"manual"``：非测试套件但执行了代码（如 ``python -c ...``）；
    - ``"none"``：非检查命令（如 ``ls`` / ``cat``）。
    """
    cmd = (command or "").strip()
    combined = f"{cmd}\n{output_text}"
    if _TEST_CMD_RE.search(combined):
        # 只检查测试命令本体之后的参数，避免 `python -m pytest` 的 `-m` 被误判为 pytest marker 筛选
        m_runner = _TEST_CMD_RE.search(cmd)
        tail_args = cmd[m_runner.end() :] if m_runner else cmd
        if _PARTIAL_TEST_RE.search(tail_args):
            return "partial"
        return "full"
    if _RUN_CODE_RE.search(cmd):
        return "manual"
    return "none"


def _call_lookup(messages: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """从消息序列里的 ``AIMessage.tool_calls`` 建立 ``tool_call_id -> {name, args}`` 索引。"""
    out: dict[str, dict[str, Any]] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls or []:
                cid = str(call.get("id") or "")
                if cid:
                    out[cid] = {
                        "name": str(call.get("name") or "").strip(),
                        "args": dict(call.get("args") or {}),
                    }
    return out


def _mcp_call_summary(tool_name: str, call_args: Mapping[str, Any], content: str) -> tuple[str, bool, bool]:
    """
    解析 MCP 工具调用的 ``(命令标识, 是否成功, 是否可能产生未知改动)``。

    只读元工具与只读目标工具标记 ``unknown_mutation=False``；写/执行类或无法判定只读的 MCP 调用
    标记 ``unknown_mutation=True``，确保未知外部改动使旧验证证据失效。
    """
    stripped = (content or "").lstrip()
    ok = not stripped.lower().startswith("error:")
    if tool_name in _MCP_READONLY_META_TOOLS:
        return f"mcp:{tool_name}", ok, False
    if tool_name == "mcp_call":
        target = str(call_args.get("name") or "unknown").strip()
        raw_args = call_args.get("arguments_json") or "{}"
        parsed_args: dict[str, Any] = {}
        if isinstance(raw_args, str):
            try:
                loaded = json.loads(raw_args)
                if isinstance(loaded, dict):
                    parsed_args = loaded
            except json.JSONDecodeError:
                parsed_args = {}
        readonly = looks_readonly_mcp_call(target, parsed_args)
        return f"mcp:{target}", ok, (ok and not readonly)
    if tool_name == "mcp_call_many":
        targets: list[str] = []
        any_mutating = False
        raw_calls = call_args.get("calls_json") or "[]"
        try:
            loaded = json.loads(raw_calls) if isinstance(raw_calls, str) else []
        except json.JSONDecodeError:
            loaded = []
        if isinstance(loaded, list):
            for item in loaded:
                if not isinstance(item, dict):
                    continue
                tname = str(item.get("name") or "").strip()
                targs = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
                if tname:
                    targets.append(tname)
                    if not looks_readonly_mcp_call(tname, targs):
                        any_mutating = True
        else:
            any_mutating = True
        try:
            body = json.loads(stripped)
            if isinstance(body, dict) and isinstance(body.get("results"), list):
                ok = any(bool(r.get("ok")) for r in body["results"])
        except json.JSONDecodeError:
            pass
        cmd = "mcp_many:" + ",".join(targets) if targets else "mcp_many"
        return cmd, ok, (ok and (any_mutating or not targets))
    # 其余自定义 mcp_ 前缀工具：默认保守按可能产生未知改动处理
    readonly = looks_readonly_mcp_call(tool_name, dict(call_args))
    return f"mcp:{tool_name}", ok, (ok and not readonly)


def build_tool_proof(
    msg: ToolMessage,
    *,
    tool_name: str,
    call_args: Mapping[str, Any] | None = None,
    changed_files: Sequence[str] = (),
    file_digests: Mapping[str, str] | None = None,
    content_digest: str = "",
) -> dict[str, Any]:
    """
    为单条 ``ToolMessage`` 构造结构化证据字典。

    覆盖文件工具（write_file / str_replace）、Shell（run_shell）和 MCP 工具，
    输出统一字段供 ``verify_edit_evidence`` 绑定版本并判定有效检查。
    """
    text = str(msg.content or "")
    stripped = text.lstrip()
    args = dict(call_args or {})
    cf = list(dict.fromkeys(str(p) for p in changed_files if p))
    fd = dict(file_digests or {})

    if tool_name in _WRITE_TOOLS:
        ok = stripped.lower().startswith("ok")
        if ok:
            m = _OK_PATH_RE.match(stripped)
            raw_path = m.group(1) if m else str(args.get("path") or "")
            path_str = Path(raw_path).as_posix().lstrip("./") if raw_path else ""
            sha = parse_sha_field(text)
            if path_str and path_str not in cf:
                cf.append(path_str)
            if path_str and sha and path_str not in fd:
                fd[path_str] = sha
        return {
            "tool": tool_name,
            "kind": "file_write",
            "changed_files": cf,
            "file_digests": fd,
            "unknown_mutation": False,
            "content_digest": content_digest,
            "check_scope": "none",
            "command": tool_name,
            "exit_code": 0 if ok else 1,
            "zero_tests": False,
            "ok": ok,
        }

    if tool_name == "run_shell":
        cmd = extract_shell_command(text) or str(args.get("command") or "").strip()
        code = _parse_exit_code(text)
        ok = not stripped.lower().startswith("error:") and (code == 0 if code is not None else True)
        scope = classify_check_scope(cmd, text)
        zero = is_zero_tests_output(text) if scope in {"full", "partial"} else False
        return {
            "tool": "run_shell",
            "kind": "shell",
            "changed_files": cf,
            "file_digests": fd,
            "unknown_mutation": False,
            "content_digest": content_digest,
            "check_scope": scope,
            "command": cmd,
            "exit_code": code,
            "zero_tests": zero,
            "ok": ok,
        }

    if tool_name.startswith("mcp_") or tool_name in _MCP_READONLY_META_TOOLS:
        cmd, ok, unknown_mut = _mcp_call_summary(tool_name, args, text)
        return {
            "tool": tool_name,
            "kind": "mcp",
            "changed_files": cf,
            "file_digests": fd,
            "unknown_mutation": unknown_mut,
            "content_digest": content_digest,
            "check_scope": "none",
            "command": cmd,
            "exit_code": 0 if ok else 1,
            "zero_tests": False,
            "ok": ok,
        }

    ok = not stripped.lower().startswith("error:")
    return {
        "tool": tool_name,
        "kind": "other",
        "changed_files": cf,
        "file_digests": fd,
        "unknown_mutation": False,
        "content_digest": content_digest,
        "check_scope": "none",
        "command": tool_name,
        "exit_code": 0 if ok else 1,
        "zero_tests": False,
        "ok": ok,
    }


def _with_proof(msg: ToolMessage, proof: dict[str, Any]) -> ToolMessage:
    """返回附加了 ``tool_proof`` 的 ``ToolMessage`` 副本，不原地修改输入消息。"""
    kwargs = dict(getattr(msg, "additional_kwargs", None) or {})
    kwargs[PROOF_KWARG_KEY] = proof
    return msg.model_copy(update={"additional_kwargs": kwargs})


def attach_tool_proofs(
    tool_messages: Sequence[ToolMessage],
    *,
    prior_messages: Sequence[Any],
    before_digests: Mapping[str, str] | None,
    after_digests: Mapping[str, str] | None,
) -> list[ToolMessage]:
    """
    为本轮全部 ``ToolMessage`` 附加结构化 ``tool_proof``。

    处理规则：
    1. 先计算整批前后工作区差异 ``(diff_paths, diff_digests)`` 与最终 ``after_digest``；
    2. 文件写工具认领自身 ``ok path=...`` 对应路径；
    3. 剩余未被文件写工具认领的磁盘改动（例如 ``run_shell`` 或 ``mcp_call`` 改写了文件）
       归属到本轮的 ``run_shell`` / 非只读 MCP 工具上，使后续验证门禁能捕捉隐式改写。
    """
    calls = _call_lookup(prior_messages)
    diff_paths: list[str] = []
    diff_digests: dict[str, str] = {}
    after_digest = ""
    if before_digests is not None and after_digests is not None:
        diff_paths, diff_digests = diff_workspace_digests(before_digests, after_digests)
        after_digest = workspace_digest(after_digests)

    # 先识别每条消息的工具名与文件写工具已认领的路径
    resolved: list[tuple[ToolMessage, str, dict[str, Any]]] = []
    claimed_by_writes: set[str] = set()
    for msg in tool_messages:
        call_info = calls.get(str(msg.tool_call_id or ""), {})
        tname = str(msg.name or "").strip() or str(call_info.get("name") or "")
        targs = dict(call_info.get("args") or {})
        resolved.append((msg, tname, targs))
        if tname in _WRITE_TOOLS and str(msg.content or "").lstrip().lower().startswith("ok"):
            m = _OK_PATH_RE.match(str(msg.content or "").lstrip())
            if m:
                claimed_by_writes.add(Path(m.group(1)).as_posix().lstrip("./"))

    # 未被文件写工具认领的磁盘改动（如 run_shell / MCP 改写）
    unclaimed_paths = [p for p in diff_paths if p not in claimed_by_writes]
    unclaimed_digests = {p: diff_digests[p] for p in unclaimed_paths if p in diff_digests}

    # 找到可承接未认领磁盘改动的工具下标（优先 run_shell，其次非只读 MCP）
    shell_indices = [i for i, (_, tn, _) in enumerate(resolved) if tn == "run_shell"]
    mcp_indices = [
        i for i, (_, tn, _) in enumerate(resolved)
        if tn.startswith("mcp_") and tn not in _MCP_READONLY_META_TOOLS
    ]
    unclaimed_owner: int | None = None
    if unclaimed_paths:
        if shell_indices:
            unclaimed_owner = shell_indices[-1]
        elif mcp_indices:
            unclaimed_owner = mcp_indices[-1]

    out: list[ToolMessage] = []
    for idx, (msg, tname, targs) in enumerate(resolved):
        cf: list[str] = []
        fd: dict[str, str] = {}
        if idx == unclaimed_owner:
            cf = list(unclaimed_paths)
            fd = dict(unclaimed_digests)
        proof = build_tool_proof(
            msg,
            tool_name=tname,
            call_args=targs,
            changed_files=cf,
            file_digests=fd,
            content_digest=after_digest,
        )
        out.append(_with_proof(msg, proof))
    return out


def extract_tool_proof(
    msg: ToolMessage,
    *,
    tool_name: str,
    call_args: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    读取 ``ToolMessage`` 上的结构化 ``tool_proof``；若历史消息未挂载，则按文本即时推断兜底。
    """
    existing = (getattr(msg, "additional_kwargs", None) or {}).get(PROOF_KWARG_KEY)
    if isinstance(existing, dict) and existing.get("tool"):
        return existing
    return build_tool_proof(msg, tool_name=tool_name, call_args=call_args)


def proof_changed_paths(messages: Sequence[Any]) -> list[str]:
    """
    从消息序列收集所有结构化改动路径（含文件写工具、Shell 改写、MCP 改写），按首次出现去重。
    """
    calls = _call_lookup(messages)
    seen: set[str] = set()
    out: list[str] = []
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        call_info = calls.get(str(msg.tool_call_id or ""), {})
        tname = str(msg.name or "").strip() or str(call_info.get("name") or "")
        proof = extract_tool_proof(msg, tool_name=tname, call_args=call_info.get("args"))
        for p in proof.get("changed_files") or []:
            if p not in seen:
                seen.add(p)
                out.append(p)
    return out


def has_unknown_mutation(messages: Sequence[Any]) -> bool:
    """判断消息序列中是否存在标记了 ``unknown_mutation=True`` 的工具调用。"""
    calls = _call_lookup(messages)
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        call_info = calls.get(str(msg.tool_call_id or ""), {})
        tname = str(msg.name or "").strip() or str(call_info.get("name") or "")
        proof = extract_tool_proof(msg, tool_name=tname, call_args=call_info.get("args"))
        if proof.get("unknown_mutation"):
            return True
    return False
