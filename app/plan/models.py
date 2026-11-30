"""
Plan 数据结构：步骤清单、各步状态、当前焦点（cursor）。

方法均为纯更新：返回新 Plan 或 state 补丁，不原地改图状态。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable, Literal, Sequence

StepStatus = Literal["pending", "in_progress", "done", "failed", "skipped"]

_VALID_STATUS: set[str] = {
    "pending",
    "in_progress",
    "done",
    "failed",
    "skipped",
}


def clamp_step_index(index: int, n: int) -> int:
    """把 cursor 限制在 ``[0, n]``；``n`` 表示全部完成（无当前步）。"""
    if n <= 0:
        return 0
    if index < 0:
        return 0
    if index > n:
        return n
    return index


def _statuses_from_index(steps: Sequence[str], step_index: int) -> list[StepStatus]:
    """按 cursor 推导默认 status：已过为 done，当前 in_progress，之后 pending。"""
    n = len(steps)
    idx = clamp_step_index(int(step_index), n)
    out: list[StepStatus] = []
    for i in range(n):
        if i < idx:
            out.append("done")
        elif i == idx and idx < n:
            out.append("in_progress")
        else:
            out.append("pending")
    return out


def _normalize_statuses(
    steps: Sequence[str],
    statuses: Sequence[str] | None,
    step_index: int,
) -> list[StepStatus]:
    """校验/补齐 statuses 长度；不合法或长度不符时按 index 重建。"""
    n = len(steps)
    if not statuses or len(statuses) != n:
        return _statuses_from_index(steps, step_index)
    out: list[StepStatus] = []
    for s in statuses:
        key = str(s).strip().lower()
        if key not in _VALID_STATUS:
            return _statuses_from_index(steps, step_index)
        out.append(key)  # type: ignore[arg-type]
    return out


@dataclass(frozen=True)
class Plan:
    """
    一次任务的计划快照（可执行状态机的精简版）。

    - steps：步骤标题列表
    - statuses：与 steps 等长的状态
    - step_index：当前焦点（0-based）；等于 len(steps) 表示全部完成
    - skipped：本轮跳过了 plan（无清单）
    - version：计划版本号（首版为 1；每次重规划 +1）
    - replan_count：已成功执行重规划的次数
    - blockers：最近一次重规划/阻塞的短说明（可选）
    """

    steps: tuple[str, ...] = ()
    statuses: tuple[StepStatus, ...] = ()
    step_index: int = 0
    skipped: bool = True
    version: int = 0
    replan_count: int = 0
    blockers: str = ""

    @classmethod
    def empty_skipped(cls) -> Plan:
        """构造「跳过规划」的空计划。"""
        return cls(
            steps=(),
            statuses=(),
            step_index=0,
            skipped=True,
            version=0,
            replan_count=0,
            blockers="",
        )

    @classmethod
    def from_steps(
        cls,
        steps: Sequence[str],
        *,
        step_index: int = 0,
        version: int = 1,
        replan_count: int = 0,
        blockers: str = "",
    ) -> Plan:
        """从步骤标题列表新建计划；默认从第 step_index 步开始执行。"""
        clean = tuple(str(s).strip() for s in steps if str(s).strip())
        if not clean:
            return cls.empty_skipped()
        idx = clamp_step_index(int(step_index), len(clean))
        statuses = tuple(_statuses_from_index(clean, idx))
        return cls(
            steps=clean,
            statuses=statuses,
            step_index=idx,
            skipped=False,
            version=max(1, int(version)),
            replan_count=max(0, int(replan_count)),
            blockers=str(blockers or "")[:500],
        )

    @classmethod
    def from_state(cls, state: dict[str, Any] | None) -> Plan:
        """
        从图 state 字典组装 Plan。

        读取 ``plan`` / ``plan_skipped`` / ``plan_step_index`` / ``plan_status``，
        以及 ``plan_version`` / ``replan_count`` / ``plan_blockers``。
        """
        raw = state or {}
        skipped = bool(raw.get("plan_skipped", True))
        version = int(raw.get("plan_version") or 0)
        replan_count = int(raw.get("replan_count") or 0)
        blockers = str(raw.get("plan_blockers") or "")[:500]
        steps_list = [str(s).strip() for s in (raw.get("plan") or []) if str(s).strip()]
        if skipped or not steps_list:
            return replace(
                cls.empty_skipped(),
                version=max(0, version),
                replan_count=max(0, replan_count),
                blockers=blockers,
            )
        index = int(raw.get("plan_step_index") or 0)
        statuses = _normalize_statuses(
            steps_list,
            raw.get("plan_status"),
            index,
        )
        index = clamp_step_index(index, len(steps_list))
        # 旧线程可能无 version：有清单则视为至少第 1 版
        if version < 1:
            version = 1
        return cls(
            steps=tuple(steps_list),
            statuses=tuple(statuses),
            step_index=index,
            skipped=False,
            version=version,
            replan_count=max(0, replan_count),
            blockers=blockers,
        )

    def to_state_updates(self) -> dict[str, Any]:
        """
        生成写入 LangGraph state 的字段补丁。

        含清单、硬进度、以及 ``plan_version`` / ``replan_count`` / ``plan_blockers``。
        """
        if self.skipped or not self.steps:
            return {
                "plan": [],
                "plan_skipped": True,
                "plan_step_index": 0,
                "plan_status": [],
                "plan_version": int(self.version),
                "replan_count": int(self.replan_count),
                "plan_blockers": str(self.blockers or ""),
            }
        return {
            "plan": list(self.steps),
            "plan_skipped": False,
            "plan_step_index": int(self.step_index),
            "plan_status": list(self.statuses),
            "plan_version": int(self.version),
            "replan_count": int(self.replan_count),
            "plan_blockers": str(self.blockers or ""),
        }

    def replan_with_steps(
        self,
        new_steps: Sequence[str],
        *,
        reason: str = "",
    ) -> Plan:
        """
        用新步骤清单做重规划：换表、cursor 归零、version+1、replan_count+1。

        不修改入参；对话/工具历史不在此删除（仍由 state.messages 保留）。
        ``reason`` 写入 blockers，供后续节点/注入参考。
        若新清单为空，返回 skipped 快照但仍累加 version/replan_count。
        """
        note = str(reason or self.blockers or "")[:500]
        next_version = int(self.version) + 1 if int(self.version) >= 1 else 1
        next_count = int(self.replan_count) + 1
        clean = tuple(str(s).strip() for s in new_steps if str(s).strip())
        if not clean:
            return replace(
                self.empty_skipped(),
                version=next_version,
                replan_count=next_count,
                blockers=note,
            )
        return Plan.from_steps(
            clean,
            step_index=0,
            version=next_version,
            replan_count=next_count,
            blockers=note,
        )

    @property
    def is_complete(self) -> bool:
        """是否所有步骤均已 done（或无步骤且 skipped）。"""
        if self.skipped or not self.steps:
            return True
        return all(s == "done" for s in self.statuses)

    def with_statuses_aligned(self) -> Plan:
        """按 step_index 重建 statuses（纠正不一致时用）。"""
        if self.skipped or not self.steps:
            return self.empty_skipped()
        idx = clamp_step_index(self.step_index, len(self.steps))
        return replace(
            self,
            step_index=idx,
            statuses=tuple(_statuses_from_index(self.steps, idx)),
        )

    def format_for_prompt(self) -> str:
        """
        生成注入 reason 的硬进度计划块；跳过或无步骤时返回空串。

        标记：``[done]`` / ``→``（当前）/ ``[ ]``（pending）/ ``[failed]``。
        """
        if self.skipped or not self.steps:
            return ""
        n = len(self.steps)
        idx = clamp_step_index(self.step_index, n)
        lines = [
            "Current task plan (follow in order; do not ignore):",
            f"Plan version={int(self.version)} replan_count={int(self.replan_count)}"
            + (
                f" blockers={self.blockers}"
                if str(self.blockers or "").strip()
                else ""
            ),
            f"Hard progress: step {min(idx + 1, n) if idx < n else n} of {n}"
            + (" (all steps done)" if idx >= n or self.is_complete else " (current focus)"),
            "Treat this block as the source of truth for which step is current;",
            "conversation memory/summary must not override this cursor.",
            "If the runtime replaced the plan (replan), follow this latest version only.",
        ]
        for i, title in enumerate(self.steps):
            status = self.statuses[i] if i < len(self.statuses) else "pending"
            if status == "done" or (idx < n and i < idx):
                mark = "[done]"
            elif status == "failed":
                mark = "[failed]"
            elif status == "skipped":
                mark = "[skip]"
            elif i == idx and idx < n:
                mark = "→"
            else:
                mark = "[ ]"
            lines.append(f"{mark} {i + 1}. {title}")
        return "\n".join(lines)


def iter_tool_results(
    tool_results: Iterable[Any],
) -> list[tuple[str, str]]:
    """
    把 ToolMessage 或 ``(name, content)`` / ``dict`` 归一成 ``(name, content)`` 列表。
    """
    out: list[tuple[str, str]] = []
    for item in tool_results or []:
        if item is None:
            continue
        if isinstance(item, tuple) and len(item) >= 2:
            out.append((str(item[0] or ""), str(item[1] if item[1] is not None else "")))
            continue
        if isinstance(item, dict):
            out.append(
                (
                    str(item.get("name") or ""),
                    str(item.get("content") if item.get("content") is not None else ""),
                )
            )
            continue
        name = str(getattr(item, "name", None) or "")
        content = getattr(item, "content", "")
        out.append((name, str(content if content is not None else "")))
    return out
