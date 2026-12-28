"""
S4-T2（RUN-RECOVER）：写入/命令/远程工具副作用意图日志、取消/审批持久化与重启对账恢复。

四个强制停止恢复语义：
1. **执行前停止**（意图已记但目标文件仍等于 ``pre_sha256``）：安全重放一次，不重复；
2. **写后回执前停止**（意图已记且目标文件摘要已等于 ``expected_post_sha256``）：重启对账自动升格为
   ``executed``，绝不重复追加或覆写；
3. **远程调用回执前停止**（``remote_mcp`` 处于 ``intent_recorded``）：外部结果未知，自动标记
   ``uncertain`` 并交人工确认，绝不自动重复远程调用；
4. **审批等待 / 取消后停止**：持久化 ``persisted_approvals`` 与 ``persisted_cancellations``，
   重启后找回待审审批；已取消任务强制 ``do_not_restart`` 绝不重启。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.config import Settings
from app.runtime.run_events import resolve_runtime_db_path


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return _sha256_bytes(path.read_bytes())


@dataclass
class SideEffectRecord:
    """单次副作用操作（写入/命令/远程工具）的持久化记录。"""

    op_id: str
    run_id: str
    thread_id: str
    step_id: str
    op_kind: str  # write | shell | remote_mcp
    target_path: str
    args_digest: str
    intent: dict[str, Any]
    pre_sha256: str | None
    expected_post_sha256: str | None
    actual_post_sha256: str | None
    status: str  # intent_recorded | executed | uncertain | confirmed | aborted
    result_summary: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """序列化记录。"""
        return asdict(self)


@dataclass
class RecoveryPlan:
    """进程重启后对指定 ``run_id`` 做工作区与持久化状态对账得出的恢复计划。"""

    run_id: str
    resume_action: str  # resume | wait_approval | confirm_uncertain_effects | do_not_restart
    cancelled: bool = False
    pending_approvals: list[dict[str, Any]] = field(default_factory=list)
    already_applied_ops: list[str] = field(default_factory=list)
    safe_to_retry_ops: list[str] = field(default_factory=list)
    uncertain_ops: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化恢复计划。"""
        return asdict(self)


class SideEffectStore:
    """
    单机 SQLite 副作用日志、持久化取消表与持久化审批表管理器。

    采用增量建表，可与 ``RunEventStore`` 共用同一 SQLite 文件，不影响既有 checkpoint 表。
    """

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self.db_path = (
            Path(db_path).resolve()
            if db_path is not None
            else resolve_runtime_db_path(settings)
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._setup_schema()

    def _setup_schema(self) -> None:
        """增量建表：副作用日志、持久化取消态、持久化审批态。"""
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS side_effect_journal (
                    op_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL DEFAULT '',
                    step_id TEXT NOT NULL DEFAULT '',
                    op_kind TEXT NOT NULL,
                    target_path TEXT NOT NULL DEFAULT '',
                    args_digest TEXT NOT NULL DEFAULT '',
                    intent_json TEXT NOT NULL DEFAULT '{}',
                    pre_sha256 TEXT,
                    expected_post_sha256 TEXT,
                    actual_post_sha256 TEXT,
                    status TEXT NOT NULL DEFAULT 'intent_recorded',
                    result_summary TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_side_effect_run
                ON side_effect_journal(run_id, created_at);
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS persisted_cancellations (
                    run_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    cancelled_at REAL NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS persisted_approvals (
                    approval_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL DEFAULT '',
                    action_digest TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'waiting',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_persisted_approvals_run
                ON persisted_approvals(run_id, status);
                """
            )

    def close(self) -> None:
        """关闭 SQLite 连接。"""
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # 取消与审批持久化
    # ------------------------------------------------------------------

    def persist_cancellation(
        self, run_id: str, *, thread_id: str = "", reason: str = "user_cancel"
    ) -> None:
        """持久化取消标记，重启后不会再次启动已取消任务。"""
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                self._conn.execute(
                    """
                    INSERT INTO persisted_cancellations (run_id, thread_id, reason, cancelled_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        thread_id = COALESCE(NULLIF(excluded.thread_id, ''), persisted_cancellations.thread_id),
                        reason = excluded.reason,
                        cancelled_at = excluded.cancelled_at
                    """,
                    (run_id, thread_id, reason, now),
                )
                self._conn.execute("COMMIT;")
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def is_cancelled_persisted(self, run_id: str) -> bool:
        """检查指定 ``run_id`` 是否已持久化取消。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM persisted_cancellations WHERE run_id = ?", (run_id,)
            ).fetchone()
            return row is not None

    def upsert_approval(
        self,
        approval_id: str,
        *,
        run_id: str,
        thread_id: str = "",
        action_digest: str = "",
        status: str = "waiting",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """持久化审批状态（``waiting`` / ``approved`` / ``rejected``）。"""
        now = time.time()
        pjson = json.dumps(payload or {}, ensure_ascii=False)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                self._conn.execute(
                    """
                    INSERT INTO persisted_approvals (
                        approval_id, run_id, thread_id, action_digest,
                        status, payload_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(approval_id) DO UPDATE SET
                        status = excluded.status,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (approval_id, run_id, thread_id, action_digest, status, pjson, now, now),
                )
                self._conn.execute("COMMIT;")
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise
        return {
            "approval_id": approval_id,
            "run_id": run_id,
            "thread_id": thread_id,
            "action_digest": action_digest,
            "status": status,
            "payload": payload or {},
        }

    def list_approvals(
        self, run_id: str, *, status: str | None = None
    ) -> list[dict[str, Any]]:
        """列举指定运行的持久化审批记录。"""
        with self._lock:
            if status is not None:
                rows = self._conn.execute(
                    "SELECT * FROM persisted_approvals WHERE run_id = ? AND status = ? ORDER BY created_at ASC",
                    (run_id, status),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM persisted_approvals WHERE run_id = ? ORDER BY created_at ASC",
                    (run_id,),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.pop("payload_json", "{}") or "{}")
                except ValueError:
                    d["payload"] = {}
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # 副作用意图与回执日志
    # ------------------------------------------------------------------

    def _row_to_op(self, row: sqlite3.Row) -> SideEffectRecord:
        try:
            intent = json.loads(row["intent_json"] or "{}")
        except ValueError:
            intent = {}
        return SideEffectRecord(
            op_id=str(row["op_id"]),
            run_id=str(row["run_id"]),
            thread_id=str(row["thread_id"] or ""),
            step_id=str(row["step_id"] or ""),
            op_kind=str(row["op_kind"]),
            target_path=str(row["target_path"] or ""),
            args_digest=str(row["args_digest"] or ""),
            intent=intent,
            pre_sha256=row["pre_sha256"],
            expected_post_sha256=row["expected_post_sha256"],
            actual_post_sha256=row["actual_post_sha256"],
            status=str(row["status"]),
            result_summary=str(row["result_summary"] or ""),
            created_at=float(row["created_at"] or 0.0),
            updated_at=float(row["updated_at"] or 0.0),
        )

    def record_intent(
        self,
        op_id: str,
        *,
        run_id: str,
        op_kind: str,
        step_id: str = "",
        thread_id: str = "",
        target_path: str = "",
        intent: dict[str, Any] | None = None,
        pre_sha256: str | None = None,
        expected_post_sha256: str | None = None,
    ) -> SideEffectRecord:
        """
        在执行副作用前落盘操作 ID、执行意图与前后预期摘要（幂等：已存在则返回原记录）。
        """
        now = time.time()
        intent_obj = intent or {}
        intent_json = json.dumps(intent_obj, ensure_ascii=False, sort_keys=True)
        digest = _sha256_bytes(intent_json.encode("utf-8"))[:16]
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                existing = self._conn.execute(
                    "SELECT * FROM side_effect_journal WHERE op_id = ?", (op_id,)
                ).fetchone()
                if existing is not None:
                    self._conn.execute("COMMIT;")
                    return self._row_to_op(existing)
                self._conn.execute(
                    """
                    INSERT INTO side_effect_journal (
                        op_id, run_id, thread_id, step_id, op_kind,
                        target_path, args_digest, intent_json,
                        pre_sha256, expected_post_sha256, status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'intent_recorded', ?, ?)
                    """,
                    (
                        op_id,
                        run_id,
                        thread_id,
                        step_id,
                        op_kind,
                        target_path,
                        digest,
                        intent_json,
                        pre_sha256,
                        expected_post_sha256,
                        now,
                        now,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM side_effect_journal WHERE op_id = ?", (op_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                return self._row_to_op(row)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def record_outcome(
        self,
        op_id: str,
        *,
        status: str = "executed",
        actual_post_sha256: str | None = None,
        result_summary: str = "",
    ) -> SideEffectRecord:
        """更新操作执行结果回执（``executed`` / ``uncertain`` / ``confirmed`` / ``aborted``）。"""
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                self._conn.execute(
                    """
                    UPDATE side_effect_journal
                    SET status = ?,
                        actual_post_sha256 = COALESCE(?, actual_post_sha256),
                        result_summary = ?,
                        updated_at = ?
                    WHERE op_id = ?
                    """,
                    (status, actual_post_sha256, result_summary, now, op_id),
                )
                row = self._conn.execute(
                    "SELECT * FROM side_effect_journal WHERE op_id = ?", (op_id,)
                ).fetchone()
                self._conn.execute("COMMIT;")
                if row is None:
                    raise KeyError(f"unknown op_id: {op_id}")
                return self._row_to_op(row)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def get_op(self, op_id: str) -> SideEffectRecord | None:
        """按操作 ID 读取副作用记录。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM side_effect_journal WHERE op_id = ?", (op_id,)
            ).fetchone()
            return self._row_to_op(row) if row is not None else None

    def list_ops(self, run_id: str) -> list[SideEffectRecord]:
        """按创建时间升序列举指定运行的全部副作用记录。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM side_effect_journal WHERE run_id = ? ORDER BY created_at ASC",
                (run_id,),
            ).fetchall()
            return [self._row_to_op(r) for r in rows]

    def reconcile_on_restart(
        self,
        run_id: str,
        *,
        workspace_root: Path | str | None = None,
    ) -> RecoveryPlan:
        """
        进程重启后对指定运行执行持久化状态与工作区文件对账。

        规则优先级：
        1. 已持久化取消 → ``do_not_restart``（绝不重启已取消任务）；
        2. 对所有 ``intent_recorded`` 记录比对磁盘文件摘要：
           - 文件已达 ``expected_post_sha256`` → 自动升级为 ``executed``（避免重复追加/覆写）；
           - 文件仍为 ``pre_sha256`` → 允许安全执行一次（``safe_to_retry_ops``）；
           - 远程调用 ``remote_mcp`` 或无确定文件指纹 → 升级为 ``uncertain``（需人工确认，不重复远程调用）；
        3. 若存在 ``uncertain`` → ``confirm_uncertain_effects``；
        4. 若存在 ``waiting`` 审批 → ``wait_approval``；
        5. 否则可安全 ``resume``。
        """
        if self.is_cancelled_persisted(run_id):
            return RecoveryPlan(
                run_id=run_id,
                resume_action="do_not_restart",
                cancelled=True,
                reason="run was cancelled before restart; refusing to restart",
            )

        ws = Path(workspace_root).resolve() if workspace_root is not None else None
        already_applied: list[str] = []
        safe_retry: list[str] = []
        uncertain: list[str] = []

        for op in self.list_ops(run_id):
            if op.status in {"executed", "confirmed", "aborted"}:
                if op.status in {"executed", "confirmed"}:
                    already_applied.append(op.op_id)
                continue
            if op.status == "uncertain":
                uncertain.append(op.op_id)
                continue

            # status == "intent_recorded"（中途中断未收到回执）
            if op.op_kind == "remote_mcp":
                self.record_outcome(
                    op.op_id,
                    status="uncertain",
                    result_summary="process stopped before remote receipt; human confirmation required",
                )
                uncertain.append(op.op_id)
                continue

            if ws is not None and op.target_path:
                cur_sha = _file_sha256((ws / op.target_path).resolve())
                if op.expected_post_sha256 and cur_sha == op.expected_post_sha256:
                    self.record_outcome(
                        op.op_id,
                        status="executed",
                        actual_post_sha256=cur_sha,
                        result_summary="reconciled on restart: workspace file already matches expected post digest",
                    )
                    already_applied.append(op.op_id)
                elif cur_sha == op.pre_sha256:
                    safe_retry.append(op.op_id)
                else:
                    self.record_outcome(
                        op.op_id,
                        status="uncertain",
                        actual_post_sha256=cur_sha,
                        result_summary="workspace file differs from both pre and expected post digests",
                    )
                    uncertain.append(op.op_id)
            else:
                self.record_outcome(
                    op.op_id,
                    status="uncertain",
                    result_summary="no verifiable workspace digest after crash; human confirmation required",
                )
                uncertain.append(op.op_id)

        pending_approvals = self.list_approvals(run_id, status="waiting")

        if uncertain:
            return RecoveryPlan(
                run_id=run_id,
                resume_action="confirm_uncertain_effects",
                pending_approvals=pending_approvals,
                already_applied_ops=already_applied,
                safe_to_retry_ops=safe_retry,
                uncertain_ops=uncertain,
                reason=f"{len(uncertain)} external/uncertain operation(s) require human confirmation before resuming",
            )
        if pending_approvals:
            return RecoveryPlan(
                run_id=run_id,
                resume_action="wait_approval",
                pending_approvals=pending_approvals,
                already_applied_ops=already_applied,
                safe_to_retry_ops=safe_retry,
                reason=f"{len(pending_approvals)} pending approval(s) recovered from persistence",
            )
        return RecoveryPlan(
            run_id=run_id,
            resume_action="resume",
            already_applied_ops=already_applied,
            safe_to_retry_ops=safe_retry,
            reason="all side effects reconciled; safe to resume",
        )

    def execute_file_append_idempotent(
        self,
        *,
        op_id: str,
        run_id: str,
        workspace_root: Path,
        rel_path: str,
        append_text: str,
        step_id: str = "",
        crash_before_write: bool = False,
        crash_before_receipt: bool = False,
    ) -> SideEffectRecord:
        """
        幂等文件追加执行器（支持故障注入测试执行前崩溃与写后回执前崩溃）：
        - 若该 ``op_id`` 已 ``executed``，直接返回零重复追加；
        - 若重启对账已确认磁盘内容等于 ``expected_post_sha256``，直接升格返回零重复追加。
        """
        target = (workspace_root / rel_path).resolve()
        existing = self.get_op(op_id)
        if existing is not None:
            if existing.status in {"executed", "confirmed"}:
                return existing
            cur_sha = _file_sha256(target)
            if existing.expected_post_sha256 and cur_sha == existing.expected_post_sha256:
                return self.record_outcome(
                    op_id,
                    status="executed",
                    actual_post_sha256=cur_sha,
                    result_summary="idempotent skip: already written before crash",
                )
            if existing.status == "uncertain":
                raise RuntimeError(f"op {op_id} is uncertain; human confirmation required")

        pre_bytes = target.read_bytes() if target.is_file() else b""
        pre_sha = _sha256_bytes(pre_bytes) if target.is_file() else None
        post_bytes = pre_bytes + append_text.encode("utf-8")
        exp_post_sha = _sha256_bytes(post_bytes)

        self.record_intent(
            op_id,
            run_id=run_id,
            op_kind="write",
            step_id=step_id,
            target_path=rel_path,
            intent={"action": "append", "rel_path": rel_path, "bytes": len(append_text.encode("utf-8"))},
            pre_sha256=pre_sha,
            expected_post_sha256=exp_post_sha,
        )
        if crash_before_write:
            raise RuntimeError("simulated crash before write")

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(post_bytes)
        if crash_before_receipt:
            raise RuntimeError("simulated crash after write before receipt")

        return self.record_outcome(
            op_id,
            status="executed",
            actual_post_sha256=_file_sha256(target),
            result_summary="appended cleanly",
        )

    def execute_remote_idempotent(
        self,
        *,
        op_id: str,
        run_id: str,
        remote_fn: Callable[[], str],
        intent: dict[str, Any],
        step_id: str = "",
        crash_before_receipt: bool = False,
    ) -> SideEffectRecord:
        """
        幂等远程工具调用封装：
        - 已执行直接复用；
        - 若曾写意图但回执前崩溃（``intent_recorded`` / ``uncertain``），绝不自动二次调用，
          要求先经人工确认。
        """
        existing = self.get_op(op_id)
        if existing is not None:
            if existing.status in {"executed", "confirmed"}:
                return existing
            # 只要之前已记录远程调用意图，恢复时绝不可自动重复发起外部请求
            self.record_outcome(
                op_id,
                status="uncertain",
                result_summary="remote call outcome unknown after interruption; confirmation required",
            )
            raise RuntimeError(
                f"remote op {op_id} has unknown external outcome; refusing automatic duplicate call"
            )

        self.record_intent(
            op_id,
            run_id=run_id,
            op_kind="remote_mcp",
            step_id=step_id,
            intent=intent,
        )
        res = remote_fn()
        if crash_before_receipt:
            raise RuntimeError("simulated crash after remote call before receipt")
        return self.record_outcome(
            op_id,
            status="executed",
            result_summary=str(res),
        )
