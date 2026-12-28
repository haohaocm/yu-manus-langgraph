"""
S4-T5（TRACE-REPLAY）：禁网、禁写原仓的离线确定性状态机回放与首个分歧定位。

工作原理：
1. ``trace_to_fixture(trace_dict)``：将 S4-T4 导出的脱敏轨迹转为确定性测试夹具
   ``ReplayFixture``（每步绑定 ``input_digest``、固定模型响应与固定工具结果）。
2. ``replay_trace_offline(fixture, actual_step_inputs=...)``：
   - 纯内存推进状态机，**绝不发起任何网络请求，绝不写入任何原仓文件**；
   - 逐步计算或核对输入摘要 ``input_digest``：
     - 匹配则注入固定模型响应与固定工具结果推进下一步；
     - 一旦某步输入摘要与夹具不一致，**立即在该步停止**并输出第一处分歧位置、
       期望摘要、实际摘要及差异键，帮助快速把线上失败轨迹沉淀为稳定回归夹具。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping


@dataclass(frozen=True)
class ReplayStepFixture:
    """单步离线回放夹具：输入摘要 + 固定模型响应 + 固定工具结果。"""

    step_id: str
    input_digest: str
    model_tier: str
    model_response: str
    tool_results: list[str] = field(default_factory=list)
    verification_state: str = ""
    event_types: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化单步夹具。"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReplayStepFixture:
        """反序列化单步夹具。"""
        return cls(
            step_id=str(data["step_id"]),
            input_digest=str(data["input_digest"]),
            model_tier=str(data.get("model_tier", "")),
            model_response=str(data.get("model_response", "")),
            tool_results=list(data.get("tool_results") or []),
            verification_state=str(data.get("verification_state", "")),
            event_types=list(data.get("event_types") or []),
        )


@dataclass
class ReplayFixture:
    """由脱敏轨迹生成的完整离线回放测试夹具。"""

    fixture_id: str
    source_run_id: str
    expected_status: str
    expected_verification_state: str
    steps: list[ReplayStepFixture] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化夹具以便落盘成回归测试夹具文件。"""
        return {
            "schema_version": 1,
            "fixture_id": self.fixture_id,
            "source_run_id": self.source_run_id,
            "expected_status": self.expected_status,
            "expected_verification_state": self.expected_verification_state,
            "steps": [s.to_dict() for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReplayFixture:
        """从 JSON 字典加载回放夹具。"""
        return cls(
            fixture_id=str(data["fixture_id"]),
            source_run_id=str(data["source_run_id"]),
            expected_status=str(data["expected_status"]),
            expected_verification_state=str(data.get("expected_verification_state", "unverified")),
            steps=[ReplayStepFixture.from_dict(x) for x in (data.get("steps") or [])],
        )


@dataclass
class ReplayOutcome:
    """离线状态机回放结果（含首个分歧点诊断）。"""

    ok: bool
    diverged: bool
    replayed_steps: int
    final_status: str
    final_verification_state: str
    first_divergence_step: str | None = None
    first_divergence_index: int | None = None
    expected_digest: str | None = None
    actual_digest: str | None = None
    divergence_detail: str = ""
    side_effects_count: int = 0
    network_calls_count: int = 0
    state_trace: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化回放报告。"""
        return asdict(self)


def compute_replay_input_digest(payload: Any) -> str:
    """将任意输入对象规范化计算为 16 位稳定 SHA-256 摘要。"""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def trace_to_fixture(
    trace_export: dict[str, Any],
    *,
    fixture_id: str | None = None,
) -> ReplayFixture:
    """
    将 S4-T4 导出的脱敏轨迹转为可保存、可离线复跑的 ``ReplayFixture`` 测试夹具。
    """
    run_id = str(trace_export.get("run_id") or "unknown_run")
    steps: list[ReplayStepFixture] = []
    for st in trace_export.get("steps") or []:
        steps.append(
            ReplayStepFixture(
                step_id=str(st["step_id"]),
                input_digest=str(st.get("input_digest") or ""),
                model_tier=str(st.get("model_tier") or ""),
                model_response=str(st.get("model_response_summary") or ""),
                tool_results=list(st.get("tool_results_summary") or []),
                verification_state=str(st.get("verification_state") or ""),
                event_types=list(st.get("event_types") or []),
            )
        )
    return ReplayFixture(
        fixture_id=fixture_id or f"fixture_{run_id}",
        source_run_id=run_id,
        expected_status=str(trace_export.get("status") or "completed"),
        expected_verification_state=str(trace_export.get("verification_state") or "unverified"),
        steps=steps,
    )


def save_replay_fixture(fixture: ReplayFixture, path: Path | str) -> Path:
    """将测试夹具落盘为 JSON 文件。"""
    p = Path(path).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(fixture.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def load_replay_fixture(path: Path | str) -> ReplayFixture:
    """从 JSON 文件加载测试夹具。"""
    return ReplayFixture.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def replay_trace_offline(
    fixture: ReplayFixture,
    *,
    actual_step_digests: Mapping[str, str] | None = None,
    override_step_inputs: Mapping[str, Any] | None = None,
) -> ReplayOutcome:
    """
    纯内存离线状态机回放（零网络、零写原仓）。

    参数：
    - ``fixture``：待回放的 ``ReplayFixture``；
    - ``actual_step_digests``：可选，每步实时计算出的输入摘要映射（默认直接复用夹具摘要模拟完全重放）；
    - ``override_step_inputs``：可选，对某一步注入变更后的输入对象以测试分歧检测。
    """
    state_trace: list[dict[str, Any]] = []
    cur_ver = "unverified"
    replayed = 0

    for idx, step in enumerate(fixture.steps):
        if override_step_inputs and step.step_id in override_step_inputs:
            actual_digest = compute_replay_input_digest(override_step_inputs[step.step_id])
        elif actual_step_digests and step.step_id in actual_step_digests:
            actual_digest = str(actual_step_digests[step.step_id])
        else:
            actual_digest = step.input_digest

        if actual_digest != step.input_digest:
            return ReplayOutcome(
                ok=False,
                diverged=True,
                replayed_steps=replayed,
                final_status="diverged",
                final_verification_state=cur_ver,
                first_divergence_step=step.step_id,
                first_divergence_index=idx,
                expected_digest=step.input_digest,
                actual_digest=actual_digest,
                divergence_detail=(
                    f"first divergence at step #{idx} ({step.step_id}): "
                    f"expected input_digest={step.input_digest}, got {actual_digest}"
                ),
                side_effects_count=0,
                network_calls_count=0,
                state_trace=state_trace,
            )

        # 纯内存状态推进：注入固定模型响应与固定工具结果，绝不调模型或写盘
        if step.verification_state:
            cur_ver = step.verification_state
        state_trace.append(
            {
                "index": idx,
                "step_id": step.step_id,
                "input_digest": actual_digest,
                "model_tier": step.model_tier,
                "model_response": step.model_response,
                "tool_results": list(step.tool_results),
                "verification_state": cur_ver,
            }
        )
        replayed += 1

    final_ver = (
        fixture.expected_verification_state
        if cur_ver == "unverified" and fixture.expected_verification_state
        else cur_ver
    )
    ok = (final_ver == fixture.expected_verification_state)
    return ReplayOutcome(
        ok=ok,
        diverged=False,
        replayed_steps=replayed,
        final_status=fixture.expected_status,
        final_verification_state=final_ver,
        side_effects_count=0,
        network_calls_count=0,
        state_trace=state_trace,
    )
