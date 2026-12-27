"""LongMemory 门面：V1 load/cache/进模；V2 开跑抽规则并写 agent.md。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import RLock

from langchain_core.language_models.chat_models import BaseChatModel

from app.config import Settings, get_settings
from app.context.long_mem.layout import (
    ensure_agent_md_skeleton,
    parse_agent_md_sections,
    render_agent_md,
)
from app.context.long_mem.load import LongMemSnapshot, load_long_mem
from app.context.long_mem.paths import agent_md_path, preferences_md_path
from app.context.long_mem.prefs_extract import extract_preferences_with_llm
from app.context.long_mem.prune import (
    PruneAuditReport,
    normalize_mem_line_key,
    prune_auto_rules,
    prune_preferences,
    prune_workspace_long_mem,
)
from app.context.long_mem.rules_extract import extract_rules_with_llm
from app.context.long_mem.rules_intent import match_remember_rules_intent
from app.security.privacy_filter import PrivacyChannel, redact_text
from app.tools.path_sandbox import get_workspace_root

# 进模默认硬帽（字符）；可用 Settings.long_mem_prompt_max_chars 覆盖
_DEFAULT_PROMPT_MAX_CHARS = 4000


@dataclass(frozen=True)
class RememberRulesOutcome:
    """V2 快路径结果：是否写入、是否建议跳过主图。"""

    triggered: bool
    written: bool
    early_exit: bool
    rules: tuple[str, ...]
    message: str
    reason: str


@dataclass(frozen=True)
class PrefUpdateOutcome:
    """V3 结束偏好更新结果。"""

    attempted: bool
    written: bool
    preferences: tuple[str, ...]
    reason: str


class LongMemory:
    """
    跨会话长期记忆（按工作根缓存）。

    V1：``refresh`` / ``get`` / ``format_reason_block``。  
    V2：``maybe_remember_rules``（触发 → LLM 抽取 → 写 Auto → 可选早退）。  
    V3：``maybe_update_preferences``（结束节点抽偏好 → 写 preferences.md）。  
    PRUNE：``prune`` 全量审计；写入成功后可选轻量去重（``LONG_MEM_PRUNE_ON_WRITE``）。
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._by_workspace: dict[str, LongMemSnapshot] = {}
        self._file_lock = RLock()

    def refresh(
        self,
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
    ) -> LongMemSnapshot:
        """从磁盘重新加载并写入 cache（开跑时调用）。"""
        root = (
            workspace if workspace is not None else get_workspace_root(settings)
        ).resolve()
        snap = load_long_mem(root)
        with self._lock:
            self._by_workspace[str(root)] = snap
        return snap

    def get(
        self,
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
    ) -> LongMemSnapshot | None:
        """返回 cache 中的快照；未 refresh 过则 None。"""
        root = (
            workspace if workspace is not None else get_workspace_root(settings)
        ).resolve()
        with self._lock:
            return self._by_workspace.get(str(root))

    def ensure(
        self,
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
    ) -> LongMemSnapshot:
        """有 cache 则返回，否则 refresh。"""
        hit = self.get(workspace, settings=settings)
        if hit is not None:
            return hit
        return self.refresh(workspace, settings=settings)

    def invalidate(self, workspace: Path | None = None) -> None:
        """丢弃某工作根 cache（写入后由 V2/V3 调用）。"""
        if workspace is None:
            with self._lock:
                self._by_workspace.clear()
            return
        key = str(workspace.resolve())
        with self._lock:
            self._by_workspace.pop(key, None)

    def format_reason_block(
        self,
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
        max_chars: int | None = None,
        focus: str = ".",
    ) -> str:
        """
        拼 reason 旁注入块；无内容时返回空串。

        格式以 ``[long_mem]`` 开头，便于 ``is_reason_control_human`` 识别。
        N1：按 ``focus`` 祖先链分层加载 ``agent.md``，分段标注 ``path=``；
        仅一层根文件时仍用 ``[long_mem.rules]`` 兼容旧测。
        ALIAS：工作根 ``AGENTS.md`` / ``CLAUDE.md`` 只读追加在规则之后。
        偏好仍只读工作根 ``preferences.md``。
        """
        s = settings or get_settings()
        limit = (
            int(max_chars)
            if max_chars is not None
            else int(getattr(s, "long_mem_prompt_max_chars", _DEFAULT_PROMPT_MAX_CHARS) or _DEFAULT_PROMPT_MAX_CHARS)
        )
        if limit <= 0:
            return ""

        from app.context.long_mem.alias import (
            dedupe_alias_text,
            load_workspace_alias_files,
        )
        from app.context.long_mem.nest import load_agent_md_layers

        snap = self.ensure(workspace, settings=s)
        layers = load_agent_md_layers(workspace, focus, settings=s)
        prefs = (snap.preferences_raw or "").strip()

        aliases: list = []
        if bool(getattr(s, "long_mem_alias_enabled", True)):
            occupied = "\n".join(layer.rules_text for layer in layers)
            for item in load_workspace_alias_files(workspace, settings=s):
                cleaned = dedupe_alias_text(item.text, occupied)
                if not cleaned:
                    continue
                aliases.append((item, cleaned))
                occupied = occupied + "\n" + cleaned

        if not layers and not prefs and not aliases:
            return ""

        parts: list[str] = ["[long_mem] cross-session memory (truncated; source=disk files)"]
        has_rules_side = bool(layers or aliases)
        rules_budget = limit // 2 if prefs else limit
        if layers:
            parts.extend(
                _format_nested_rules_segments(layers, rules_budget)
            )
        used = len("\n".join(parts))
        alias_budget = max(0, rules_budget - max(0, used - len(parts[0]) - (1 if layers else 0)))
        if not layers:
            alias_budget = rules_budget
        elif alias_budget < 48 and aliases:
            # 规则很长时仍给别名留一点可见尾巴，避免完全看不见外来约定
            alias_budget = min(48, max(16, rules_budget // 8))
        for item, cleaned in aliases:
            if alias_budget <= 0:
                break
            header = f"[long_mem.alias path={item.rel_path}]"
            parts.append(header)
            body_budget = max(0, alias_budget - len(header) - 1)
            body = _truncate(cleaned, body_budget) if body_budget else ""
            if body:
                parts.append(body)
            alias_budget = max(0, alias_budget - len(header) - len(body) - 2)
        if prefs:
            parts.append("[long_mem.preferences]")
            pref_budget = limit // 2 if has_rules_side else limit
            parts.append(_truncate(prefs, pref_budget))
        text = "\n".join(parts)
        if len(text) > limit:
            text = text[: max(0, limit - 1)] + "…"
        return text

    def append_auto_rules(
        self,
        rules: list[str] | tuple[str, ...],
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
    ) -> tuple[LongMemSnapshot, tuple[str, ...]]:
        """
        把规则条文追加到工作根 ``agent.md`` 的 Auto 区，并 refresh cache。

        按条文正文去重（忽略日期前缀与大小写）；已存在的不重复追加。
        无 Human/Auto 骨架时先写入标准骨架；不覆盖 Human 区。
        若 ``LONG_MEM_PRUNE_ON_WRITE``：写成功后再轻量压 Auto 历史重复（不做冲突扫描）。

        返回 ``(snapshot, 实际新追加的条文正文元组)``。
        """
        s = settings or get_settings()
        root = (
            workspace if workspace is not None else get_workspace_root(s)
        ).resolve()
        path = agent_md_path(root)
        candidates = [str(r).strip() for r in rules if str(r).strip()]
        if not candidates:
            return self.ensure(root, settings=s), ()

        with self._file_lock:
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
            else:
                raw = ensure_agent_md_skeleton()

            if "## Human" not in raw and "## Auto" not in raw:
                # 旧无分区文件：原文进 Human，新规则进 Auto
                preamble = "# Agent rules"
                human = raw.strip()
                auto = ""
                other: dict[str, str] = {}
            else:
                sec = parse_agent_md_sections(raw)
                preamble = sec.preamble or "# Agent rules"
                human = sec.human
                auto = sec.auto
                other = dict(sec.other)

            existing = _collect_auto_dedupe_keys(auto or "")
            to_add_bodies: list[str] = []
            bullets: list[str] = []
            for body in candidates:
                safe_body = redact_text(
                    body, channel=PrivacyChannel.MEMORY, settings=s
                )
                key = normalize_mem_line_key(safe_body)
                if not key or key in existing:
                    continue
                to_add_bodies.append(safe_body)
                bullets.append(_format_auto_bullet(safe_body))
                existing.add(key)

            if not bullets:
                return self.refresh(root, settings=s), ()

            auto_block = (auto or "").rstrip()
            addition = "\n".join(bullets)
            auto_new = f"{auto_block}\n{addition}".strip() if auto_block else addition
            text = render_agent_md(
                preamble=preamble,
                human=human,
                auto=auto_new,
                other=other,
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

        self._maybe_prune_on_write_auto(root, settings=s)
        return self.refresh(root, settings=s), tuple(to_add_bodies)

    def maybe_remember_rules(
        self,
        user_text: str,
        model: BaseChatModel,
        *,
        workspace: Path | None = None,
        settings: Settings | None = None,
    ) -> RememberRulesOutcome:
        """
        V2 开跑快路径：启发式触发 → LLM 抽规则 → 写 Auto；可建议 early_exit。

        未触发或抽取失败/空规则 → ``written=False``，调用方继续主图。
        """
        s = settings or get_settings()
        if not bool(getattr(s, "long_mem_rules_fastpath_enabled", True)):
            return RememberRulesOutcome(
                False, False, False, (), "", "fastpath_disabled"
            )

        intent = match_remember_rules_intent(user_text)
        if not intent.matched:
            return RememberRulesOutcome(
                False, False, False, (), "", intent.reason
            )

        extracted = extract_rules_with_llm(user_text, model)
        if not extracted.rules:
            return RememberRulesOutcome(
                True,
                False,
                False,
                (),
                "",
                f"extract_empty:{extracted.reason}",
            )

        _snap, added = self.append_auto_rules(
            extracted.rules, workspace, settings=s
        )
        early = bool(extracted.only_remember or intent.only_remember_heuristic)
        # 启发式与 LLM 不一致时：以 LLM only_remember 为准；LLM 未标 true 则不早退
        if extracted.raw_ok:
            early = bool(extracted.only_remember)

        if not added:
            lines = "；".join(extracted.rules)
            msg = f"长期规则已存在（未重复写入）：{lines}"
            return RememberRulesOutcome(
                triggered=True,
                written=False,
                early_exit=early,
                rules=extracted.rules,
                message=msg,
                reason="all_duplicates",
            )

        lines = "；".join(added)
        msg = f"已写入长期规则到 agent.md（Auto）：{lines}"
        return RememberRulesOutcome(
            triggered=True,
            written=True,
            early_exit=early,
            rules=added,
            message=msg,
            reason="written",
        )

    def append_preferences(
        self,
        preferences: list[str] | tuple[str, ...],
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
    ) -> LongMemSnapshot:
        """
        追加偏好到 ``preferences.md``（去重），并 refresh cache。

        若 ``LONG_MEM_PRUNE_ON_WRITE``：写成功后再轻量压偏好历史重复。
        """
        s = settings or get_settings()
        root = (
            workspace if workspace is not None else get_workspace_root(s)
        ).resolve()
        path = preferences_md_path(root)
        new_bullets = [
            _format_auto_bullet(
                redact_text(str(p), channel=PrivacyChannel.MEMORY, settings=s)
            )
            for p in preferences
            if str(p).strip()
        ]
        if not new_bullets:
            return self.ensure(root, settings=s)

        with self._file_lock:
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
            else:
                raw = "# Preferences\n\n"
            existing_keys = {
                normalize_mem_line_key(line)
                for line in raw.splitlines()
                if line.strip().startswith("-")
            }
            existing_keys.discard("")
            to_add: list[str] = []
            for b in new_bullets:
                key_body = normalize_mem_line_key(b)
                if not key_body or key_body in existing_keys:
                    continue
                to_add.append(b)
                existing_keys.add(key_body)
            if not to_add:
                return self.refresh(root, settings=s)
            body = raw.rstrip() + "\n" + "\n".join(to_add) + "\n"
            if not body.lstrip().startswith("#"):
                body = "# Preferences\n\n" + body
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")

        self._maybe_prune_on_write_prefs(root, settings=s)
        return self.refresh(root, settings=s)

    def _maybe_prune_on_write_auto(
        self,
        root: Path,
        *,
        settings: Settings,
    ) -> None:
        """写入 Auto 成功后：开关开启则只跑 ``prune_auto_rules``（不去扫冲突）。"""
        if not bool(getattr(settings, "long_mem_prune_on_write", True)):
            return
        prune_auto_rules(
            root, settings=settings, dry_run=False, file_lock=self._file_lock
        )

    def _maybe_prune_on_write_prefs(
        self,
        root: Path,
        *,
        settings: Settings,
    ) -> None:
        """写入偏好成功后：开关开启则只跑 ``prune_preferences``。"""
        if not bool(getattr(settings, "long_mem_prune_on_write", True)):
            return
        prune_preferences(
            root, settings=settings, dry_run=False, file_lock=self._file_lock
        )

    def maybe_update_preferences(
        self,
        *,
        user_text: str,
        assistant_text: str = "",
        model: BaseChatModel,
        status: str = "completed",
        workspace: Path | None = None,
        settings: Settings | None = None,
    ) -> PrefUpdateOutcome:
        """
        V3：正常结束时抽偏好并写盘；cancelled / 开关关闭则跳过。
        """
        s = settings or get_settings()
        if not bool(getattr(s, "long_mem_prefs_on_persist_enabled", True)):
            return PrefUpdateOutcome(False, False, (), "prefs_disabled")
        if str(status or "").strip().lower() == "cancelled":
            return PrefUpdateOutcome(False, False, (), "cancelled_skip")

        extracted = extract_preferences_with_llm(
            user_text=user_text,
            assistant_text=assistant_text,
            model=model,
        )
        if not extracted.preferences:
            return PrefUpdateOutcome(
                True, False, (), f"extract_empty:{extracted.reason}"
            )

        self.append_preferences(
            extracted.preferences, workspace, settings=s
        )
        return PrefUpdateOutcome(
            True, True, extracted.preferences, "written"
        )

    def prune(
        self,
        workspace: Path | None = None,
        *,
        settings: Settings | None = None,
        dry_run: bool = False,
    ) -> PruneAuditReport:
        """
        PRUNE：事后字面去重 Auto + preferences，并带上冲突 / 过期 / 误桶报告。

        成功写盘后 refresh cache；``dry_run`` 不改文件、不 refresh。
        过期与误桶只进报告，不删、不搬迁。
        """
        s = settings or get_settings()
        root = (
            workspace if workspace is not None else get_workspace_root(s)
        ).resolve()
        report = prune_workspace_long_mem(
            root,
            settings=s,
            dry_run=dry_run,
            file_lock=self._file_lock,
        )
        if not dry_run and (report.auto_rewritten or report.prefs_rewritten):
            self.refresh(root, settings=s)
        return report


def _format_auto_bullet(rule: str) -> str:
    """Auto 区一行：日期前缀 + 条文。"""
    body = str(rule or "").strip().lstrip("-").strip()
    return f"- [{date.today().isoformat()}] {body}"


def _collect_auto_dedupe_keys(auto_section: str) -> set[str]:
    """从 Auto 区已有行收集去重键。"""
    keys: set[str] = set()
    for line in (auto_section or "").splitlines():
        s = line.strip()
        if not s.startswith("-"):
            continue
        k = normalize_mem_line_key(s)
        if k:
            keys.add(k)
    return keys


_STORE = LongMemory()


def get_long_memory() -> LongMemory:
    """进程内默认 LongMemory 单例（按 workspace 键隔离 cache）。"""
    return _STORE


def refresh_long_mem_on_ingress(*, settings: Settings | None = None) -> LongMemSnapshot:
    """开跑钩子：按当前 WORKSPACE_ROOT refresh cache。"""
    return get_long_memory().refresh(settings=settings)


def format_long_mem_reason_block(
    *,
    settings: Settings | None = None,
    focus: str = ".",
) -> str:
    """reason 节点用：从 cache/ensure 生成截断注入块；可传 ``focus`` 做 NEST 按需加载。"""
    return get_long_memory().format_reason_block(settings=settings, focus=focus)


def _format_nested_rules_segments(
    layers: tuple,
    rules_budget: int,
) -> list[str]:
    """
    将多层 agent.md 规则写成分段提示。

    预算：根层保底约 40%；剩余优先给最深一层，再回填中间层。
    仅一层且为根 ``agent.md`` 时用 ``[long_mem.rules]`` 兼容旧格式。
    """
    from app.context.long_mem.nest import AgentMdLayer

    typed: list[AgentMdLayer] = list(layers)
    if not typed or rules_budget <= 0:
        return []

    if len(typed) == 1 and typed[0].rel_path == "agent.md":
        return [
            "[long_mem.rules]",
            _truncate(typed[0].rules_text, rules_budget),
        ]

    root = typed[0]
    deeper = typed[1:]
    root_share = max(64, int(rules_budget * 0.4)) if deeper else rules_budget
    root_share = min(root_share, rules_budget)
    rest = max(0, rules_budget - root_share)

    out: list[str] = []
    out.append(f"[long_mem.rules path={root.rel_path}]")
    out.append(_truncate(root.rules_text, root_share))

    if not deeper or rest <= 0:
        return out

    # 最深优先占用剩余预算的大部分
    deep = deeper[-1]
    mid = deeper[:-1]
    deep_share = max(64, int(rest * 0.7)) if mid else rest
    deep_share = min(deep_share, rest)
    mid_budget = max(0, rest - deep_share)

    out.append(f"[long_mem.rules path={deep.rel_path}]")
    out.append(_truncate(deep.rules_text, deep_share))

    if mid and mid_budget > 0:
        each = max(32, mid_budget // len(mid))
        for layer in mid:
            out.append(f"[long_mem.rules path={layer.rel_path}]")
            out.append(_truncate(layer.rules_text, each))
    return out


def _truncate(text: str, max_chars: int) -> str:
    """按字符截断正文；超限末尾加省略号。"""
    t = (text or "").strip()
    if max_chars <= 0 or len(t) <= max_chars:
        return t
    if max_chars <= 1:
        return "…"
    return t[: max_chars - 1] + "…"
