"""
S4-T0（RUN-EVENT）：单机 SQLite 运行事件持久化存储（先写库再推送）。

核心保证：
1. **严格递增且唯一的序号**：每个 ``run_id`` 内的 ``seq`` 从 1 开始单调递增（事务级 ``BEGIN IMMEDIATE`` 串行化，
   多线程并发写入也不会冲突或乱序）。
2. **每个运行最多一条终态事件**：数据库层 + 应用层双重拦截；一旦某 ``run_id`` 已写入终态
   （``done`` / ``error`` / ``cancelled``），后续重复终态事件会被幂等忽略，绝不产生双终态。
3. **正文与指标解耦**：耗时（``duration_ms``）、费用（``cost_cny``）、价格来源（``price_source``）、
   Token（``tokens_in`` / ``tokens_out``）、档位与步骤号均存入独立标量列；即使执行 ``strip_event_bodies``
   删去所有正文与载荷，``summarize_run_metrics`` 仍可准确汇总总费用与总耗时。
4. **写入即脱敏**：``summary_redacted`` 与 ``payload_json`` 落盘前经过 S1-T1 ``redact_text`` 与图片 Base64 剥离。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from app.config import Settings, get_settings
from app.security.privacy_filter import PrivacyChannel, redact_text
from app.tools.path_sandbox import project_root

TERMINAL_EVENT_TYPES: frozenset[str] = frozenset({"done", "error", "cancelled"})


@dataclass(frozen=True)
class PersistedRunEvent:
    """单条已落盘的运行事件记录。"""

    run_id: str
    seq: int
    step_id: str
    event_type: str
    duration_ms: float = 0.0
    cost_cny: float = 0.0
    price_source: str = "unknown"
    tokens_in: int = 0
    tokens_out: int = 0
    model_tier: str = ""
    model_name: str = ""
    is_terminal: bool = False
    summary_redacted: str = ""
    payload: dict[str, Any] | None = None
    created_at: float = 0.0

    def to_sse_dict(self) -> dict[str, Any]:
        """转换为向前端/订阅方推送的完整事件字典（包含 ``seq`` 与脱敏摘要）。"""
        base = dict(self.payload) if isinstance(self.payload, dict) else {}
        base.setdefault("type", self.event_type)
        base["run_id"] = self.run_id
        base["seq"] = self.seq
        base["step_id"] = self.step_id
        base["duration_ms"] = self.duration_ms
        base["cost_cny"] = self.cost_cny
        base["price_source"] = self.price_source
        base["is_terminal"] = self.is_terminal
        if self.summary_redacted:
            base.setdefault("summary_redacted", self.summary_redacted)
        return base

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 字典。"""
        return asdict(self)


@dataclass
class RunMetricsSummary:
    """从标量列汇总的运行指标（不依赖事件正文）。"""

    run_id: str
    status: str
    event_count: int
    terminal_count: int
    terminal_seq: int | None
    total_duration_ms: float
    total_cost_cny: float
    total_tokens_in: int
    total_tokens_out: int
    cost_by_price_source: dict[str, float] = field(default_factory=dict)
    counts_by_type: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化指标汇总。"""
        return asdict(self)


def _strip_data_uri_and_redact(obj: Any, *, settings: Settings | None = None) -> Any:
    """递归对字典/列表/字符串执行 S1-T1 脱敏并移除 data:image Base64 正文。"""
    if isinstance(obj, str):
        if "data:image/" in obj and ";base64," in obj:
            return "[IMAGE_DATA_URI_REDACTED]"
        return redact_text(obj, channel=PrivacyChannel.LOG, settings=settings)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in {"image_b64", "content_b64", "raw_bytes", "data_uri"}:
                out[k] = "[REDACTED_BINARY]"
            else:
                out[k] = _strip_data_uri_and_redact(v, settings=settings)
        return out
    if isinstance(obj, list):
        return [_strip_data_uri_and_redact(x, settings=settings) for x in obj]
    return obj


def resolve_runtime_db_path(settings: Settings | None = None) -> Path:
    """解析单机运行态 SQLite 文件路径（独立增量库，绝不破坏旧 checkpoint 表）。"""
    s = settings or get_settings()
    raw = str(getattr(s, "runtime_events_sqlite_path", "") or "").strip() or (
        "artifacts/runtime/run_events.sqlite"
    )
    p = Path(raw)
    if not p.is_absolute():
        p = project_root() / p
    return p.resolve()


class RunEventStore:
    """
    基于单机 SQLite（WAL）的运行与事件持久化存储。

    支持：
    - 并发安全追加事件（先写库获取严格递增 ``seq`` 再触发 ``on_persisted`` 回调推送）；
    - 数据库级唯一终态保证（局部唯一索引 ``idx_run_events_single_terminal``）；
    - 历史裁剪（记录 ``min_retained_seq`` 供 S4-T1 判断游标是否过期）；
    - 删除正文后仍可准确汇总成本、耗时与 Token。
    """

    def __init__(
        self,
        db_path: Path | str | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings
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
            isolation_level=None,  # 手动控制 BEGIN IMMEDIATE 事务
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._setup_schema()

    def _setup_schema(self) -> None:
        """增量建表（幂等，保留已有表与数据）。"""
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_records (
                    run_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL DEFAULT '',
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    idempotency_key TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running',
                    verification_state TEXT NOT NULL DEFAULT 'unverified',
                    attachment_ids_json TEXT NOT NULL DEFAULT '[]',
                    min_retained_seq INTEGER NOT NULL DEFAULT 1,
                    last_seq INTEGER NOT NULL DEFAULT 0,
                    terminal_seq INTEGER,
                    final_answer_summary TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_run_records_idem
                ON run_records(owner_id, idempotency_key)
                WHERE idempotency_key != '';
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_events (
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    step_id TEXT NOT NULL DEFAULT '',
                    event_type TEXT NOT NULL,
                    duration_ms REAL NOT NULL DEFAULT 0.0,
                    cost_cny REAL NOT NULL DEFAULT 0.0,
                    price_source TEXT NOT NULL DEFAULT 'unknown',
                    tokens_in INTEGER NOT NULL DEFAULT 0,
                    tokens_out INTEGER NOT NULL DEFAULT 0,
                    model_tier TEXT NOT NULL DEFAULT '',
                    model_name TEXT NOT NULL DEFAULT '',
                    is_terminal INTEGER NOT NULL DEFAULT 0,
                    summary_redacted TEXT NOT NULL DEFAULT '',
                    payload_json TEXT,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                """
            )
            # 数据库级强约束：同一 run_id 最多只能有一条 is_terminal=1 的终态事件
            self._conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_run_events_single_terminal
                ON run_events(run_id)
                WHERE is_terminal = 1;
                """
            )

    def close(self) -> None:
        """关闭 SQLite 连接。"""
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def ensure_run(
        self,
        run_id: str,
        *,
        thread_id: str = "",
        owner_id: str = "local",
        idempotency_key: str = "",
        attachment_ids: Sequence[str] | None = None,
        status: str = "running",
    ) -> dict[str, Any]:
        """登记或读取一条运行主记录（幂等）。"""
        now = time.time()
        att_json = json.dumps(list(attachment_ids or []), ensure_ascii=False)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                row = self._conn.execute(
                    "SELECT * FROM run_records WHERE run_id = ?", (run_id,)
                ).fetchone()
                if row is None:
                    self._conn.execute(
                        """
                        INSERT INTO run_records (
                            run_id, thread_id, owner_id, idempotency_key, status,
                            attachment_ids_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            thread_id,
                            owner_id or "local",
                            (idempotency_key or "").strip(),
                            status,
                            att_json,
                            now,
                            now,
                        ),
                    )
                    row = self._conn.execute(
                        "SELECT * FROM run_records WHERE run_id = ?", (run_id,)
                    ).fetchone()
                self._conn.execute("COMMIT;")
                return dict(row)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def find_run_by_idempotency(
        self,
        idempotency_key: str,
        *,
        owner_id: str = "local",
    ) -> dict[str, Any] | None:
        """按归属与幂等键查询已持久化的运行主记录。"""
        key = (idempotency_key or "").strip()
        if not key:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM run_records
                WHERE owner_id = ? AND idempotency_key = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (owner_id or "local", key),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """查询单条运行主记录。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM run_records WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            d = dict(row)
            try:
                d["attachment_ids"] = json.loads(d.get("attachment_ids_json") or "[]")
            except ValueError:
                d["attachment_ids"] = []
            return d

    def append_event(
        self,
        run_id: str,
        event_type: str,
        *,
        step_id: str = "",
        payload: dict[str, Any] | None = None,
        summary: str = "",
        duration_ms: float = 0.0,
        cost_cny: float = 0.0,
        price_source: str = "unknown",
        tokens_in: int = 0,
        tokens_out: int = 0,
        model_tier: str = "",
        model_name: str = "",
        is_terminal: bool | None = None,
        thread_id: str = "",
        on_persisted: Callable[[PersistedRunEvent], None] | None = None,
    ) -> PersistedRunEvent | None:
        """
        先写库再推送：在单事务中为 ``run_id`` 分配严格递增的 ``seq`` 并持久化事件。

        若事件为终态且该 ``run_id`` 已有终态事件，则幂等跳过并返回 ``None``，
        确保每个 run 永远最多只有一条终态事件。
        写库提交成功后才会调用 ``on_persisted(event)``。
        """
        etype = (event_type or "event").strip()
        terminal = (
            bool(is_terminal)
            if is_terminal is not None
            else (etype in TERMINAL_EVENT_TYPES)
        )
        redacted_payload = (
            _strip_data_uri_and_redact(payload, settings=self._settings)
            if payload is not None
            else None
        )
        raw_summary = summary or (
            str(redacted_payload.get("summary") or redacted_payload.get("node") or etype)
            if isinstance(redacted_payload, dict)
            else etype
        )
        redacted_summary = redact_text(
            raw_summary, channel=PrivacyChannel.LOG, settings=self._settings
        )
        payload_json = (
            json.dumps(redacted_payload, ensure_ascii=False)
            if redacted_payload is not None
            else None
        )
        now = time.time()

        persisted: PersistedRunEvent | None = None
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                rec = self._conn.execute(
                    "SELECT * FROM run_records WHERE run_id = ?", (run_id,)
                ).fetchone()
                if rec is None:
                    self._conn.execute(
                        """
                        INSERT INTO run_records (
                            run_id, thread_id, owner_id, idempotency_key, status,
                            attachment_ids_json, created_at, updated_at
                        ) VALUES (?, ?, 'local', '', 'running', '[]', ?, ?)
                        """,
                        (run_id, thread_id, now, now),
                    )
                    last_seq = 0
                    existing_terminal = None
                else:
                    last_seq = int(rec["last_seq"] or 0)
                    existing_terminal = rec["terminal_seq"]

                # 已有终态时，忽略后续重复终态写入（保证全运行唯一终态）
                if terminal and existing_terminal is not None:
                    self._conn.execute("COMMIT;")
                    return None

                next_seq = last_seq + 1
                self._conn.execute(
                    """
                    INSERT INTO run_events (
                        run_id, seq, step_id, event_type,
                        duration_ms, cost_cny, price_source,
                        tokens_in, tokens_out, model_tier, model_name,
                        is_terminal, summary_redacted, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        next_seq,
                        str(step_id or ""),
                        etype,
                        max(0.0, float(duration_ms or 0.0)),
                        max(0.0, float(cost_cny or 0.0)),
                        str(price_source or "unknown"),
                        max(0, int(tokens_in or 0)),
                        max(0, int(tokens_out or 0)),
                        str(model_tier or ""),
                        str(model_name or ""),
                        1 if terminal else 0,
                        redacted_summary,
                        payload_json,
                        now,
                    ),
                )

                # 更新运行主表摘要
                new_status = rec["status"] if rec is not None else "running"
                new_ver = rec["verification_state"] if rec is not None else "unverified"
                new_tid = thread_id or (rec["thread_id"] if rec is not None else "")
                final_sum = rec["final_answer_summary"] if rec is not None else ""
                err_txt = rec["error"] if rec is not None else ""

                if isinstance(redacted_payload, dict):
                    if redacted_payload.get("thread_id"):
                        new_tid = str(redacted_payload["thread_id"])
                    if redacted_payload.get("verification_state"):
                        new_ver = str(redacted_payload["verification_state"])
                    if etype == "hitl_required":
                        new_status = "waiting_hitl"
                    elif etype == "done":
                        new_status = str(redacted_payload.get("status") or "completed")
                        ans = str(
                            redacted_payload.get("answer")
                            or redacted_payload.get("final_answer")
                            or ""
                        )
                        if ans:
                            final_sum = ans[:400]
                    elif etype == "error":
                        new_status = "error"
                        err_txt = str(redacted_payload.get("error") or err_txt)[:400]
                    elif etype == "cancelled":
                        new_status = "cancelled"
                elif etype == "cancelled":
                    new_status = "cancelled"
                elif etype == "error":
                    new_status = "error"
                elif etype == "done":
                    new_status = "completed"

                term_seq_val = next_seq if terminal else existing_terminal
                self._conn.execute(
                    """
                    UPDATE run_records
                    SET thread_id = ?, status = ?, verification_state = ?,
                        last_seq = ?, terminal_seq = ?,
                        final_answer_summary = ?, error = ?, updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        new_tid,
                        new_status,
                        new_ver,
                        next_seq,
                        term_seq_val,
                        final_sum,
                        err_txt,
                        now,
                        run_id,
                    ),
                )
                self._conn.execute("COMMIT;")

                persisted = PersistedRunEvent(
                    run_id=run_id,
                    seq=next_seq,
                    step_id=str(step_id or ""),
                    event_type=etype,
                    duration_ms=max(0.0, float(duration_ms or 0.0)),
                    cost_cny=max(0.0, float(cost_cny or 0.0)),
                    price_source=str(price_source or "unknown"),
                    tokens_in=max(0, int(tokens_in or 0)),
                    tokens_out=max(0, int(tokens_out or 0)),
                    model_tier=str(model_tier or ""),
                    model_name=str(model_name or ""),
                    is_terminal=terminal,
                    summary_redacted=redacted_summary,
                    payload=redacted_payload,
                    created_at=now,
                )
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

        # 事务提交落盘之后才通知订阅者（先写库再推送）
        if persisted is not None and on_persisted is not None:
            on_persisted(persisted)
        return persisted

    def _row_to_event(self, row: sqlite3.Row) -> PersistedRunEvent:
        payload_obj: dict[str, Any] | None = None
        if row["payload_json"]:
            try:
                payload_obj = json.loads(row["payload_json"])
            except ValueError:
                payload_obj = None
        return PersistedRunEvent(
            run_id=str(row["run_id"]),
            seq=int(row["seq"]),
            step_id=str(row["step_id"] or ""),
            event_type=str(row["event_type"]),
            duration_ms=float(row["duration_ms"] or 0.0),
            cost_cny=float(row["cost_cny"] or 0.0),
            price_source=str(row["price_source"] or "unknown"),
            tokens_in=int(row["tokens_in"] or 0),
            tokens_out=int(row["tokens_out"] or 0),
            model_tier=str(row["model_tier"] or ""),
            model_name=str(row["model_name"] or ""),
            is_terminal=bool(row["is_terminal"]),
            summary_redacted=str(row["summary_redacted"] or ""),
            payload=payload_obj,
            created_at=float(row["created_at"] or 0.0),
        )

    def list_events(
        self,
        run_id: str,
        *,
        after_seq: int = 0,
        limit: int | None = None,
    ) -> list[PersistedRunEvent]:
        """按 ``seq`` 升序查询指定运行在 ``after_seq`` 之后的所有事件。"""
        with self._lock:
            sql = (
                "SELECT * FROM run_events WHERE run_id = ? AND seq > ? "
                "ORDER BY seq ASC"
            )
            params: list[Any] = [run_id, int(after_seq)]
            if limit is not None:
                sql += " LIMIT ?"
                params.append(max(1, int(limit)))
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_event(r) for r in rows]

    def prune_events_before(self, run_id: str, min_keep_seq: int) -> int:
        """
        裁剪指定运行 ``seq < min_keep_seq`` 的历史事件并更新 ``min_retained_seq``，
        供长任务日志保留策略与游标过期检测使用。
        """
        keep = max(1, int(min_keep_seq))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                cur = self._conn.execute(
                    "DELETE FROM run_events WHERE run_id = ? AND seq < ?",
                    (run_id, keep),
                )
                self._conn.execute(
                    """
                    UPDATE run_records
                    SET min_retained_seq = MAX(min_retained_seq, ?), updated_at = ?
                    WHERE run_id = ?
                    """,
                    (keep, time.time(), run_id),
                )
                self._conn.execute("COMMIT;")
                return int(cur.rowcount or 0)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def strip_event_bodies(self, run_id: str) -> int:
        """
        清空指定运行全部事件的正文（``payload_json`` 与 ``summary_redacted``），
        保留标量成本、耗时、Token、价格来源与类型列，满足隐私擦除与长期账单留存需求。
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                cur = self._conn.execute(
                    """
                    UPDATE run_events
                    SET payload_json = NULL, summary_redacted = ''
                    WHERE run_id = ?
                    """,
                    (run_id,),
                )
                self._conn.execute("COMMIT;")
                return int(cur.rowcount or 0)
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def summarize_run_metrics(self, run_id: str) -> RunMetricsSummary:
        """
        仅依赖标量列汇总指定运行的成本、耗时、Token 与终态计数（正文被删后仍精准一致）。
        """
        with self._lock:
            rec = self._conn.execute(
                "SELECT * FROM run_records WHERE run_id = ?", (run_id,)
            ).fetchone()
            agg = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS cnt,
                    SUM(CASE WHEN is_terminal = 1 THEN 1 ELSE 0 END) AS term_cnt,
                    COALESCE(SUM(duration_ms), 0.0) AS dur,
                    COALESCE(SUM(cost_cny), 0.0) AS cost,
                    COALESCE(SUM(tokens_in), 0) AS tin,
                    COALESCE(SUM(tokens_out), 0) AS tout
                FROM run_events
                WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            by_src_rows = self._conn.execute(
                """
                SELECT price_source, COALESCE(SUM(cost_cny), 0.0) AS c
                FROM run_events WHERE run_id = ?
                GROUP BY price_source
                """,
                (run_id,),
            ).fetchall()
            by_type_rows = self._conn.execute(
                """
                SELECT event_type, COUNT(*) AS n
                FROM run_events WHERE run_id = ?
                GROUP BY event_type
                """,
                (run_id,),
            ).fetchall()

            return RunMetricsSummary(
                run_id=run_id,
                status=str(rec["status"]) if rec is not None else "unknown",
                event_count=int(agg["cnt"] or 0),
                terminal_count=int(agg["term_cnt"] or 0),
                terminal_seq=rec["terminal_seq"] if rec is not None else None,
                total_duration_ms=round(float(agg["dur"] or 0.0), 4),
                total_cost_cny=round(float(agg["cost"] or 0.0), 6),
                total_tokens_in=int(agg["tin"] or 0),
                total_tokens_out=int(agg["tout"] or 0),
                cost_by_price_source={
                    str(r["price_source"]): round(float(r["c"] or 0.0), 6)
                    for r in by_src_rows
                },
                counts_by_type={str(r["event_type"]): int(r["n"] or 0) for r in by_type_rows},
            )


_DEFAULT_STORE_LOCK = threading.Lock()
_DEFAULT_STORE: RunEventStore | None = None


def get_run_event_store(settings: Settings | None = None) -> RunEventStore:
    """获取进程内默认 ``RunEventStore`` 单例。"""
    global _DEFAULT_STORE
    with _DEFAULT_STORE_LOCK:
        if _DEFAULT_STORE is None:
            _DEFAULT_STORE = RunEventStore(settings=settings)
        return _DEFAULT_STORE


def reset_run_event_store_for_tests() -> None:
    """单测用：关闭并清空默认 ``RunEventStore`` 单例。"""
    global _DEFAULT_STORE
    with _DEFAULT_STORE_LOCK:
        if _DEFAULT_STORE is not None:
            _DEFAULT_STORE.close()
        _DEFAULT_STORE = None
