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
from app.context.long_mem.rules_extract import extract_rules_with_llm
from app.context.long_mem.rules_intent import match_remember_rules_intent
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
    ) -> str:
        """
        拼 reason 旁注入块；无内容时返回空串。

        格式以 ``[long_mem]`` 开头，便于 ``is_reason_control_human`` 识别。
        """
        s = settings or get_settings()
        limit = (
            int(max_chars)
            if max_chars is not None
            else int(getattr(s, "long_mem_prompt_max_chars", _DEFAULT_PROMPT_MAX_CHARS) or _DEFAULT_PROMPT_MAX_CHARS)
        )
        if limit <= 0:
            return ""

        snap = self.ensure(workspace, settings=s)
        rules = (snap.rules_text or "").strip()
        prefs = (snap.preferences_raw or "").strip()
        if not rules and not prefs:
            return ""

        parts: list[str] = ["[long_mem] cross-session memory (truncated; source=disk files)"]
        if rules:
            parts.append("[long_mem.rules]")
            parts.append(_truncate(rules, limit // 2 if prefs else limit))
        if prefs:
            parts.append("[long_mem.preferences]")
            # 偏好与规则分摊额度；仅偏好时用满额度
            pref_budget = limit // 2 if rules else limit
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
    ) -> LongMemSnapshot:
        """
        把规则条文追加到工作根 ``agent.md`` 的 Auto 区，并 refresh cache。

        无 Human/Auto 骨架时先写入标准骨架；不覆盖 Human 区。
        """
        root = (
            workspace if workspace is not None else get_workspace_root(settings)
        ).resolve()
        path = agent_md_path(root)
        bullets = [_format_auto_bullet(r) for r in rules if str(r).strip()]
        if not bullets:
            return self.ensure(root, settings=settings)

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

        return self.refresh(root, settings=settings)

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

        self.append_auto_rules(extracted.rules, workspace, settings=s)
        early = bool(extracted.only_remember or intent.only_remember_heuristic)
        # 启发式与 LLM 不一致时：以 LLM only_remember 为准；LLM 未标 true 则不早退
        if extracted.raw_ok:
            early = bool(extracted.only_remember)

        lines = "；".join(extracted.rules)
        msg = f"已写入长期规则到 agent.md（Auto）：{lines}"
        return RememberRulesOutcome(
            triggered=True,
            written=True,
            early_exit=early,
            rules=extracted.rules,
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
        """追加偏好到 ``preferences.md``（去重），并 refresh cache。"""
        root = (
            workspace if workspace is not None else get_workspace_root(settings)
        ).resolve()
        path = preferences_md_path(root)
        new_bullets = [_format_auto_bullet(p) for p in preferences if str(p).strip()]
        if not new_bullets:
            return self.ensure(root, settings=settings)

        with self._file_lock:
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
            else:
                raw = "# Preferences\n\n"
            existing_lower = {
                line.strip().lstrip("-").strip().lower()
                for line in raw.splitlines()
                if line.strip().startswith("-")
            }
            to_add: list[str] = []
            for b in new_bullets:
                key = b.lstrip("-").strip().lower()
                # 去日期前缀再比一次，减少重复
                key_body = key
                if "] " in key_body:
                    key_body = key_body.split("] ", 1)[-1]
                if key in existing_lower or key_body in existing_lower:
                    continue
                to_add.append(b)
                existing_lower.add(key)
                existing_lower.add(key_body)
            if not to_add:
                return self.refresh(root, settings=settings)
            body = raw.rstrip() + "\n" + "\n".join(to_add) + "\n"
            if not body.lstrip().startswith("#"):
                body = "# Preferences\n\n" + body
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")

        return self.refresh(root, settings=settings)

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


def _format_auto_bullet(rule: str) -> str:
    """Auto 区一行：日期前缀 + 条文。"""
    body = str(rule or "").strip().lstrip("-").strip()
    return f"- [{date.today().isoformat()}] {body}"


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
) -> str:
    """reason 节点用：从 cache/ensure 生成截断注入块。"""
    return get_long_memory().format_reason_block(settings=settings)


def _truncate(text: str, max_chars: int) -> str:
    """按字符截断正文；超限末尾加省略号。"""
    t = (text or "").strip()
    if max_chars <= 0 or len(t) <= max_chars:
        return t
    if max_chars <= 1:
        return "…"
    return t[: max_chars - 1] + "…"
