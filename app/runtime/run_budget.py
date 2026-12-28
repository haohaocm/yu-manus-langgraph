"""
S4-T3（RUN-BUDGET）：按任务预算（时长/费用/Token/重复与停滞阈值）防空转守卫。

停滞判定与分级处置：
1. **区分真停滞与有效重试**：当 ``patch_digest``（代码补丁摘要）相对上一步发生变化，
   或出现新 ``evidence_digest`` 时，说明状态有真实推进，**相同命令允许重试并清零停滞计数**；
2. **连续停滞分级响应**：相同错误 + 无新证据 + 补丁不变时，依次升级处置：
   ``switch_strategy``（换策略）→ ``replan``（重规划）→ ``ask_help``（请求帮助）→
   ``stop_and_save_patch``（达到阈值终止运行并将当前补丁落盘保存）；
3. **硬预算门禁**：时长、费用或 Token 任一达到上限时，``can_start_paid_call()`` 返回 ``False``，
   绝不再启动新的付费模型调用。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class StagnationAction(str, Enum):
    """防空转守卫每步返回的控制动作。"""

    CONTINUE = "continue"
    SWITCH_STRATEGY = "switch_strategy"
    REPLAN = "replan"
    ASK_HELP = "ask_help"
    STOP_AND_SAVE_PATCH = "stop_and_save_patch"


@dataclass(frozen=True)
class RunBudgetPolicy:
    """单个任务的资源预算与防空转阈值配置。"""

    max_duration_sec: float = 300.0
    max_cost_cny: float = 2.0
    max_tokens: int = 120_000
    max_repeat_ops: int = 4
    max_stagnant_steps: int = 4


@dataclass
class BudgetDecision:
    """单步推进后预算与停滞守卫的裁决结果。"""

    action: StagnationAction
    should_stop: bool
    allow_paid_call: bool
    budget_exhausted: bool
    stagnant_streak: int
    repeat_op_count: int
    total_cost_cny: float
    total_tokens: int
    elapsed_sec: float
    reason: str
    saved_patch_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """序列化为可观测事件字典。"""
        d = asdict(self)
        d["action"] = self.action.value
        return d


class RunBudgetGuard:
    """单任务防空转与预算控制状态机。"""

    def __init__(
        self,
        run_id: str,
        policy: RunBudgetPolicy | None = None,
        *,
        clock: Any = None,
        patch_save_dir: Path | str | None = None,
    ) -> None:
        self.run_id = run_id
        self.policy = policy or RunBudgetPolicy()
        self._clock = clock or time.monotonic
        self._started_at = float(self._clock())
        self._patch_save_dir = Path(patch_save_dir).resolve() if patch_save_dir is not None else None

        self.total_cost_cny: float = 0.0
        self.total_tokens: int = 0
        self.stagnant_streak: int = 0
        self.repeat_op_count: int = 0
        self.budget_exhausted: bool = False
        self.exhausted_reason: str = ""

        self._last_error_sig: str = ""
        self._last_patch_digest: str = ""
        self._seen_evidence: set[str] = set()
        self._last_op_key: tuple[str, str] | None = None
        self.history: list[dict[str, Any]] = []

    @property
    def elapsed_sec(self) -> float:
        """自任务启动以来的已消耗秒数。"""
        return max(0.0, float(self._clock()) - self._started_at)

    def _check_budget_exhausted(
        self,
        *,
        extra_cost_cny: float = 0.0,
        extra_tokens: int = 0,
    ) -> str | None:
        if self.policy.max_duration_sec > 0 and self.elapsed_sec >= self.policy.max_duration_sec:
            return f"duration budget exhausted ({self.elapsed_sec:.1f}s >= {self.policy.max_duration_sec:.1f}s)"
        if self.policy.max_cost_cny > 0 and (self.total_cost_cny + extra_cost_cny) >= self.policy.max_cost_cny:
            return (
                f"cost budget exhausted (¥{self.total_cost_cny + extra_cost_cny:.4f} >= "
                f"¥{self.policy.max_cost_cny:.4f})"
            )
        if self.policy.max_tokens > 0 and (self.total_tokens + extra_tokens) >= self.policy.max_tokens:
            return (
                f"token budget exhausted ({self.total_tokens + extra_tokens} >= "
                f"{self.policy.max_tokens})"
            )
        return None

    def can_start_paid_call(
        self,
        *,
        estimated_cost_cny: float = 0.0,
        estimated_tokens: int = 0,
    ) -> bool:
        """
        调用付费模型前的硬门禁：预算已耗尽（或本次预计将超支）时返回 ``False``。
        """
        if self.budget_exhausted:
            return False
        reason = self._check_budget_exhausted(
            extra_cost_cny=max(0.0, float(estimated_cost_cny)),
            extra_tokens=max(0, int(estimated_tokens)),
        )
        if reason is not None:
            self.budget_exhausted = True
            self.exhausted_reason = reason
            return False
        return True

    def _save_patch_snapshot(self, patch_text: str | None, patch_digest: str) -> str | None:
        if self._patch_save_dir is None:
            return None
        self._patch_save_dir.mkdir(parents=True, exist_ok=True)
        out = self._patch_save_dir / f"{self.run_id}_stagnation_patch.json"
        out.write_text(
            json.dumps(
                {
                    "run_id": self.run_id,
                    "patch_digest": patch_digest,
                    "patch_text": patch_text or "",
                    "stagnant_streak": self.stagnant_streak,
                    "total_cost_cny": round(self.total_cost_cny, 6),
                    "total_tokens": self.total_tokens,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return str(out)

    def record_step(
        self,
        step_id: str,
        *,
        op_sig: str = "",
        error_sig: str = "",
        evidence_digest: str = "",
        patch_digest: str = "",
        cost_delta_cny: float = 0.0,
        tokens_delta: int = 0,
        patch_text: str | None = None,
    ) -> BudgetDecision:
        """
        记录一步执行状态并返回防空转/预算裁决。

        - 若 ``patch_digest`` 发生变化（代码已改）或 ``evidence_digest`` 为未见过的新证据，
          视为有效进展，重置停滞与重复计数（同一测试命令在改码后可正常重试）；
        - 否则在相同错误或重复操作下按阶梯返回：换策略 → 重规划 → 请求帮助 → 终止并保存补丁。
        """
        self.total_cost_cny += max(0.0, float(cost_delta_cny))
        self.total_tokens += max(0, int(tokens_delta))

        err = (error_sig or "").strip()
        ev = (evidence_digest or "").strip()
        pd = (patch_digest or "").strip()
        op = (op_sig or "").strip()

        patch_changed = bool(self.history) and (pd != self._last_patch_digest)
        new_evidence = bool(ev) and (ev not in self._seen_evidence)
        if ev:
            self._seen_evidence.add(ev)

        if patch_changed or new_evidence or not self.history:
            # 有实质进展（改了代码或拿到新证据）：清零停滞计数
            self.stagnant_streak = 0
            self.repeat_op_count = 1 if op else 0
        else:
            same_err = bool(err) and (err == self._last_error_sig)
            op_key = (op, pd)
            same_op = bool(op) and (op_key == self._last_op_key)
            if same_op:
                self.repeat_op_count += 1
            else:
                self.repeat_op_count = 1 if op else 0

            if same_err or same_op:
                self.stagnant_streak += 1
            else:
                self.stagnant_streak = 0

        self._last_error_sig = err
        self._last_patch_digest = pd
        self._last_op_key = (op, pd) if op else None

        # 先检硬预算
        exhaust_reason = self._check_budget_exhausted()
        if exhaust_reason is not None:
            self.budget_exhausted = True
            self.exhausted_reason = exhaust_reason
            saved = self._save_patch_snapshot(patch_text, pd)
            dec = BudgetDecision(
                action=StagnationAction.STOP_AND_SAVE_PATCH,
                should_stop=True,
                allow_paid_call=False,
                budget_exhausted=True,
                stagnant_streak=self.stagnant_streak,
                repeat_op_count=self.repeat_op_count,
                total_cost_cny=round(self.total_cost_cny, 6),
                total_tokens=self.total_tokens,
                elapsed_sec=round(self.elapsed_sec, 3),
                reason=exhaust_reason,
                saved_patch_path=saved,
            )
            self.history.append({"step_id": step_id, **dec.to_dict()})
            return dec

        # 检停滞/重复阈值
        hit_stop = (
            self.stagnant_streak >= self.policy.max_stagnant_steps
            or self.repeat_op_count >= self.policy.max_repeat_ops
        )
        if hit_stop:
            saved = self._save_patch_snapshot(patch_text, pd)
            dec = BudgetDecision(
                action=StagnationAction.STOP_AND_SAVE_PATCH,
                should_stop=True,
                allow_paid_call=False,
                budget_exhausted=False,
                stagnant_streak=self.stagnant_streak,
                repeat_op_count=self.repeat_op_count,
                total_cost_cny=round(self.total_cost_cny, 6),
                total_tokens=self.total_tokens,
                elapsed_sec=round(self.elapsed_sec, 3),
                reason=(
                    f"stagnation threshold reached (streak={self.stagnant_streak}, "
                    f"repeat={self.repeat_op_count}); stopped and saved patch"
                ),
                saved_patch_path=saved,
            )
            self.history.append({"step_id": step_id, **dec.to_dict()})
            return dec

        # 阶梯响应：1=换策略 → 2=重规划 → 3=请求帮助
        if self.stagnant_streak == 1:
            action = StagnationAction.SWITCH_STRATEGY
            reason = "repeated failure with unchanged patch; switch strategy"
        elif self.stagnant_streak == 2:
            action = StagnationAction.REPLAN
            reason = "still stagnant after strategy switch; trigger replan"
        elif self.stagnant_streak >= 3:
            action = StagnationAction.ASK_HELP
            reason = "persistent stagnation; request human guidance before stopping"
        else:
            action = StagnationAction.CONTINUE
            reason = "progressing within budget"

        dec = BudgetDecision(
            action=action,
            should_stop=False,
            allow_paid_call=True,
            budget_exhausted=False,
            stagnant_streak=self.stagnant_streak,
            repeat_op_count=self.repeat_op_count,
            total_cost_cny=round(self.total_cost_cny, 6),
            total_tokens=self.total_tokens,
            elapsed_sec=round(self.elapsed_sec, 3),
            reason=reason,
        )
        self.history.append({"step_id": step_id, **dec.to_dict()})
        return dec
