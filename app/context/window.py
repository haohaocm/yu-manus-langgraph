"""回合切割与近窗/过期双桶（不做摘要）。"""

from __future__ import annotations

from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage


@dataclass(frozen=True)
class Turn:
    """
    一个模型回合（turn）：从一条 AIMessage 起，到下一条 AIMessage 之前。

    典型形态：``[AIMessage(tool_calls=...)] + [ToolMessage, ...]``。
    ``index`` 为在本次 ``segment_turns`` 结果中的 0-based 序号。
    """

    index: int
    messages: tuple[BaseMessage, ...]

    @property
    def ai(self) -> AIMessage:
        """返回本回合的首条 AI 消息。"""
        head = self.messages[0]
        if not isinstance(head, AIMessage):
            raise TypeError("Turn 必须以 AIMessage 开头")
        return head


def peel_first_user(
    messages: list[BaseMessage],
) -> tuple[HumanMessage | None, list[BaseMessage]]:
    """
    拆出首条用户问题与其余消息。

    首条 ``HumanMessage`` 在投影里通常始终保留；回合切割只针对 ``rest``。
    """
    first_user: HumanMessage | None = None
    rest: list[BaseMessage] = []
    for msg in messages:
        if first_user is None and isinstance(msg, HumanMessage):
            first_user = msg
            continue
        rest.append(msg)
    return first_user, rest


def segment_turns(messages: list[BaseMessage]) -> list[Turn]:
    """
    把消息列表切成全部回合（从早到晚）。

    - 以每条 ``AIMessage`` 开启新回合，其后连续的非 AI 消息（多为 ToolMessage）归入同一回合。
    - 第一条 AI 之前的前缀（若有）不进入任何 Turn（调用方用 ``peel_first_user`` 处理首问）。
    - 若没有 AIMessage，返回空列表。
    """
    turns: list[Turn] = []
    current: list[BaseMessage] | None = None

    for msg in messages:
        if isinstance(msg, AIMessage):
            if current is not None:
                turns.append(Turn(index=len(turns), messages=tuple(current)))
            current = [msg]
        else:
            if current is None:
                continue
            current.append(msg)

    if current is not None:
        turns.append(Turn(index=len(turns), messages=tuple(current)))
    return turns


def split_recent_older(
    turns: list[Turn],
    k: int,
) -> tuple[list[Turn], list[Turn]]:
    """
    将回合列表分成近窗与更早两桶。

    - ``recent``：最近 ``k`` 个回合（原文将进投影）
    - ``older``：被挤出近窗的更早回合（留给摘要/pointers）

    若 ``len(turns) <= k``，则 ``older`` 为空、``recent`` 为全部。
    若 ``k <= 0``，则 ``recent`` 为空、``older`` 为全部。
    """
    if k <= 0:
        return [], list(turns)
    if len(turns) <= k:
        return list(turns), []
    return list(turns[-k:]), list(turns[:-k])


def flatten_turns(turns: list[Turn]) -> list[BaseMessage]:
    """把若干 Turn 按顺序展平为消息列表。"""
    out: list[BaseMessage] = []
    for turn in turns:
        out.extend(turn.messages)
    return out
