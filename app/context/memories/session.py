"""会话记忆门面：账本 + 提交/抑制策略 + 表面查询。"""

from __future__ import annotations

from typing import Any, Mapping, MutableMapping

from langchain_core.messages import BaseMessage

from app.context.surface import filter_surface_messages


class SessionMemory:
    """
    线程级会话视图：正文在 ``messages``，可见性由 committed / suppressed 决定。

    MVP 不另建内容表；查询近窗用 ``surface_messages``。
    """

    def __init__(
        self,
        *,
        messages: list[BaseMessage] | None = None,
        committed_run_ids: list[str] | None = None,
        suppressed_run_ids: list[str] | None = None,
        commit_mode: bool = True,
    ) -> None:
        """
        构造会话视图。

        ``commit_mode=False`` 表示 state 无 committed 键（旧线程），表面仅按 suppress 过滤。
        """
        self._messages: list[BaseMessage] = list(messages or [])
        self._committed: list[str] = list(committed_run_ids or [])
        self._suppressed: list[str] = list(suppressed_run_ids or [])
        self._commit_mode = bool(commit_mode)

    @classmethod
    def from_state(cls, state: Mapping[str, Any] | None) -> SessionMemory:
        """从图谱 state 包装会话账本与提交策略。"""
        src = state or {}
        commit_mode = "committed_run_ids" in src
        return cls(
            messages=list(src.get("messages") or []),
            committed_run_ids=list(src.get("committed_run_ids") or []),
            suppressed_run_ids=list(src.get("suppressed_run_ids") or []),
            commit_mode=commit_mode,
        )

    def promote(self, run_id: str) -> SessionMemory:
        """幂等把 ``run_id`` 记入已提交名单，返回 self 便于链式调用。"""
        # 延迟导入，避免 memories ↔ runtime.ingress 环依赖
        from app.runtime.persist_run import append_committed_run_id

        self._committed = append_committed_run_id(self._committed, run_id)
        self._commit_mode = True
        return self

    def suppress(self, run_id: str) -> SessionMemory:
        """幂等把 ``run_id`` 记入隐藏名单，返回 self。"""
        from app.runtime.persist_run import append_suppressed_run_id

        self._suppressed = append_suppressed_run_id(self._suppressed, run_id)
        return self

    def raw_messages(self) -> list[BaseMessage]:
        """完整账本副本（含未提交/已抑制段）。"""
        return list(self._messages)

    def surface_messages(self, current_run_id: str = "") -> list[BaseMessage]:
        """
        表面近窗素材：已提交 ∪ 当前 run，去掉 suppress。

        旧线程无 committed 键时仅按 suppress 过滤。
        """
        committed_arg: list[str] | None
        if self._commit_mode:
            committed_arg = list(self._committed)
        else:
            committed_arg = None
        return filter_surface_messages(
            self._messages,
            self._suppressed,
            committed_run_ids=committed_arg,
            current_run_id=current_run_id,
        )

    def as_state_patch(self) -> dict[str, Any]:
        """写回 committed / suppressed（不覆盖 messages）。"""
        patch: dict[str, Any] = {
            "suppressed_run_ids": list(self._suppressed),
        }
        if self._commit_mode:
            patch["committed_run_ids"] = list(self._committed)
        return patch

    def apply_lists_to(
        self,
        target: MutableMapping[str, Any],
        *,
        status: str = "",
    ) -> None:
        """
        按终态把名单写进 target（如 last_values）。

        ``cancelled`` 只强调 suppress 已更新；名单本身以当前对象为准。
        """
        _ = status  # 保留参数便于调用方语义清晰
        target["suppressed_run_ids"] = list(self._suppressed)
        if self._commit_mode:
            target["committed_run_ids"] = list(self._committed)
