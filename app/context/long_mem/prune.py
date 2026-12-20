"""
LONG-MEM-PRUNE：事后字面去重（P0）+ 启发式冲突审计（P1）+ 过期/误桶报告（P2b）。

本模块不调用 LLM；冲突、过期、误桶只进报告，不自动删条、不搬迁。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from threading import RLock

from app.config import Settings, get_settings
from app.context.long_mem.layout import (
    parse_agent_md_sections,
    render_agent_md,
)
from app.context.long_mem.paths import agent_md_path, preferences_md_path
from app.tools.path_sandbox import get_workspace_root

# 主题词表：同一主题上「必须」与「禁止」并存 → 可疑冲突
_TOPIC_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("pytest", ("pytest", "单元测试", "跑测试", "跑 pytest", "测试用例")),
    ("network", ("外网", "联网", "访问网络", "http://", "https://")),
    ("delete", ("删文件", "删除文件", "删除目录", "rm -", "delete file")),
    ("shell", ("run_shell", "执行 shell", "终端命令")),
)

_MUST_MARKERS: tuple[str, ...] = (
    "必须",
    "应当",
    "务必",
    "总是",
    "always",
    "must ",
    "must:",
    "should ",
)
_FORBID_MARKERS: tuple[str, ...] = (
    "禁止",
    "不要",
    "切勿",
    "勿",
    "never",
    "forbid",
    "不允许",
    "严禁",
    "禁止跑",
)

# 偏好里出现这些，倾向判定为规则误入（宁可多报，供人看）
_RULEISH_PREF_MARKERS: tuple[str, ...] = (
    "pytest",
    "pathlib",
    "os.path",
    "必须",
    "禁止",
    "提交代码",
    "提交前",
    "跑测试",
    "run_shell",
)

_DATE_RE = re.compile(r"\[(\d{4}-\d{2}-\d{2})\]")


def normalize_mem_line_key(rule_or_line: str) -> str:
    """
    记忆条文去重键：小写正文；去掉 bullet 与 ``[日期]`` 前缀。

    供 ``append_*`` 写入时与 ``prune_*`` 事后扫库共用，避免两套逻辑漂移。
    """
    key = str(rule_or_line or "").strip().lstrip("-").strip().lower()
    if "] " in key:
        key = key.split("] ", 1)[-1].strip()
    return key


@dataclass
class PruneConflict:
    """一条可疑冲突对（仅审计，不自动删除）。"""

    a: str
    b: str
    reason: str


@dataclass
class ExpiredMemLine:
    """一条超过天数阈值的记忆行（只报告，不删除）。"""

    line: str
    source: str
    dated: str
    age_days: int


@dataclass
class MisbucketHint:
    """疑似规则误入 preferences 的一条（只报告，不搬迁）。"""

    line: str
    reason: str


@dataclass
class PruneAuditReport:
    """一次 prune 的审计结果：去重明细 + 冲突 + 过期 + 误桶。"""

    dry_run: bool = False
    auto_removed: list[str] = field(default_factory=list)
    prefs_removed: list[str] = field(default_factory=list)
    auto_kept: int = 0
    prefs_kept: int = 0
    conflicts: list[PruneConflict] = field(default_factory=list)
    expired: list[ExpiredMemLine] = field(default_factory=list)
    misbucket: list[MisbucketHint] = field(default_factory=list)
    auto_rewritten: bool = False
    prefs_rewritten: bool = False


def _polarity(text: str) -> str | None:
    """
    粗分极性：``must`` / ``forbid`` / None。

    同时命中时以 forbid 优先（「禁止必须…」少见，偏保守多报）。
    """
    t = text or ""
    has_forbid = any(m in t for m in _FORBID_MARKERS)
    has_must = any(m in t for m in _MUST_MARKERS)
    if has_forbid:
        return "forbid"
    if has_must:
        return "must"
    return None


def _topics_hit(text: str) -> list[str]:
    """返回正文命中的主题 id 列表。"""
    t = (text or "").lower()
    # 中文主题词用原文再扫一遍
    raw = text or ""
    hits: list[str] = []
    for topic_id, kws in _TOPIC_KEYWORDS:
        for kw in kws:
            if kw.lower() in t or kw in raw:
                hits.append(topic_id)
                break
    return hits


def detect_line_conflicts(lines: list[str] | tuple[str, ...]) -> list[PruneConflict]:
    """
    P1：对条目列表做启发式对立检测（不调 LLM、不写盘）。

    规则：同一主题下同时存在「必须类」与「禁止类」条文 → 记一条 ``oppose_must_forbid:<topic>``。
    """
    # topic -> {"must": [lines], "forbid": [lines]}
    buckets: dict[str, dict[str, list[str]]] = {}
    for line in lines or []:
        body = normalize_mem_line_key(line)
        if not body:
            continue
        pol = _polarity(body)
        if not pol:
            continue
        for topic in _topics_hit(body):
            slot = buckets.setdefault(topic, {"must": [], "forbid": []})
            slot[pol].append(str(line).strip())

    out: list[PruneConflict] = []
    seen: set[tuple[str, str, str]] = set()
    for topic, sides in buckets.items():
        for a in sides.get("must") or []:
            for b in sides.get("forbid") or []:
                ka, kb = normalize_mem_line_key(a), normalize_mem_line_key(b)
                if not ka or not kb or ka == kb:
                    continue
                pair = tuple(sorted((ka, kb))) + (topic,)
                if pair in seen:
                    continue
                seen.add(pair)
                out.append(
                    PruneConflict(
                        a=a,
                        b=b,
                        reason=f"oppose_must_forbid:{topic}",
                    )
                )
    return out


def load_auto_preference_bullets(
    workspace: Path | None = None,
    *,
    settings: Settings | None = None,
) -> tuple[list[str], list[str]]:
    """
    只读加载工作根 Auto 与 preferences 的 bullet 行（供冲突审计）。

    不修改文件。
    """
    root = (
        workspace if workspace is not None else get_workspace_root(settings)
    ).resolve()
    auto_lines: list[str] = []
    prefs_lines: list[str] = []
    ap = agent_md_path(root)
    if ap.is_file():
        sec = parse_agent_md_sections(ap.read_text(encoding="utf-8"))
        auto_lines = _iter_bullet_lines(sec.auto or "")
    pp = preferences_md_path(root)
    if pp.is_file():
        prefs_lines = _iter_bullet_lines(pp.read_text(encoding="utf-8"))
    return auto_lines, prefs_lines


def _iter_bullet_lines(section: str) -> list[str]:
    """取出以 ``-`` 开头的条目行（保留原文字符串）。"""
    out: list[str] = []
    for line in (section or "").splitlines():
        s = line.strip()
        if s.startswith("-"):
            out.append(s)
    return out


def _dedupe_bullet_lines(lines: list[str]) -> tuple[list[str], list[str]]:
    """
    按 ``normalize_mem_line_key`` 去重，保留首次出现。

    返回 ``(保留行, 被去掉的原文行)``。
    """
    kept: list[str] = []
    removed: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = normalize_mem_line_key(line)
        if not key:
            continue
        if key in seen:
            removed.append(line)
            continue
        seen.add(key)
        kept.append(line)
    return kept, removed


def prune_auto_rules(
    workspace: Path | None = None,
    *,
    settings: Settings | None = None,
    dry_run: bool = False,
    file_lock: RLock | None = None,
) -> tuple[list[str], list[str], bool]:
    """
    事后清理工作根 ``agent.md`` Auto 区字面重复行。

    只改 Auto；Human / preamble / other 原样保留。
    返回 ``(kept_lines, removed_lines, did_rewrite)``。
    """
    root = (
        workspace if workspace is not None else get_workspace_root(settings)
    ).resolve()
    path = agent_md_path(root)
    lock = file_lock or RLock()

    with lock:
        if not path.is_file():
            return [], [], False
        raw = path.read_text(encoding="utf-8")
        sec = parse_agent_md_sections(raw)
        bullets = _iter_bullet_lines(sec.auto or "")
        kept, removed = _dedupe_bullet_lines(bullets)
        if not removed:
            return kept, [], False

        auto_new = "\n".join(kept)
        if dry_run:
            return kept, removed, False

        text = render_agent_md(
            preamble=sec.preamble or "# Agent rules",
            human=sec.human,
            auto=auto_new,
            other=dict(sec.other),
        )
        path.write_text(text, encoding="utf-8")
        return kept, removed, True


def prune_preferences(
    workspace: Path | None = None,
    *,
    settings: Settings | None = None,
    dry_run: bool = False,
    file_lock: RLock | None = None,
) -> tuple[list[str], list[str], bool]:
    """
    事后清理工作根 ``preferences.md`` 中重复偏好行。

    返回 ``(kept_lines, removed_lines, did_rewrite)``。
    """
    root = (
        workspace if workspace is not None else get_workspace_root(settings)
    ).resolve()
    path = preferences_md_path(root)
    lock = file_lock or RLock()

    with lock:
        if not path.is_file():
            return [], [], False
        raw = path.read_text(encoding="utf-8")
        bullets = _iter_bullet_lines(raw)
        kept, removed = _dedupe_bullet_lines(bullets)
        if not removed:
            return kept, [], False

        if dry_run:
            return kept, removed, False

        # 保留文件头（到第一条 bullet 之前），再接去重后的条目
        head_lines: list[str] = []
        for line in raw.splitlines():
            if line.strip().startswith("-"):
                break
            head_lines.append(line)
        head = "\n".join(head_lines).rstrip()
        if not head.lstrip().startswith("#"):
            head = "# Preferences"
        body = head + "\n\n" + "\n".join(kept) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return kept, removed, True


def _parse_bullet_date(line: str) -> date | None:
    """从 bullet 抽出 ``[YYYY-MM-DD]``；解析失败则视为无日期。"""
    m = _DATE_RE.search(line or "")
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def detect_expired_lines(
    lines: list[str] | tuple[str, ...],
    *,
    source: str,
    expire_days: int,
    today: date | None = None,
) -> list[ExpiredMemLine]:
    """
    P2b：找出超过 ``expire_days`` 的带日期条目。

    ``expire_days<=0`` 时关闭。无日期行不报过期。不写盘。
    """
    if expire_days <= 0:
        return []
    ref = today or date.today()
    out: list[ExpiredMemLine] = []
    for line in lines or []:
        raw = str(line).strip()
        if not raw:
            continue
        d = _parse_bullet_date(raw)
        if d is None:
            continue
        age = (ref - d).days
        if age > expire_days:
            out.append(
                ExpiredMemLine(
                    line=raw,
                    source=source,
                    dated=d.isoformat(),
                    age_days=age,
                )
            )
    return out


def detect_misbucket_prefs(
    prefs_lines: list[str] | tuple[str, ...],
    agent_lines: list[str] | tuple[str, ...] | None = None,
) -> list[MisbucketHint]:
    """
    P2b：扫描 preferences，标出疑似规则误入。

    命中条件：与 agent.md 正文键相同，或正文含规则向标记。不写盘、不搬迁。
    """
    agent_keys = {
        normalize_mem_line_key(x)
        for x in (agent_lines or [])
        if normalize_mem_line_key(x)
    }
    out: list[MisbucketHint] = []
    seen: set[str] = set()
    for line in prefs_lines or []:
        raw = str(line).strip()
        key = normalize_mem_line_key(raw)
        if not key or key in seen:
            continue
        reason = ""
        if key in agent_keys:
            reason = "already_in_agent_md"
        else:
            low = key.lower()
            for marker in _RULEISH_PREF_MARKERS:
                if marker.lower() in low or marker in raw:
                    reason = f"ruleish_marker:{marker}"
                    break
        if not reason:
            continue
        seen.add(key)
        out.append(MisbucketHint(line=raw, reason=reason))
    return out


def _load_agent_rule_lines(
    workspace: Path,
) -> list[str]:
    """只读收集 Human + Auto bullet，供误桶对照。"""
    ap = agent_md_path(workspace)
    if not ap.is_file():
        return []
    sec = parse_agent_md_sections(ap.read_text(encoding="utf-8"))
    return [
        *_iter_bullet_lines(sec.human or ""),
        *_iter_bullet_lines(sec.auto or ""),
    ]


def prune_workspace_long_mem(
    workspace: Path | None = None,
    *,
    settings: Settings | None = None,
    dry_run: bool = False,
    file_lock: RLock | None = None,
    today: date | None = None,
) -> PruneAuditReport:
    """
    对工作根执行 Auto + 偏好事后去重，并做 P1 冲突审计与 P2b 过期/误桶报告。

    ``dry_run=True`` 时只报告将删除的重复行，不写盘。
    冲突 / 过期 / 误桶始终只报告，不删条、不搬迁、不改 Human。
    冲突与 P2b 扫描对象为去重后的保留行（与写盘结果一致）。
    """
    s = settings or get_settings()
    lock = file_lock
    auto_kept, auto_rm, auto_rw = prune_auto_rules(
        workspace, settings=s, dry_run=dry_run, file_lock=lock
    )
    prefs_kept, prefs_rm, prefs_rw = prune_preferences(
        workspace, settings=s, dry_run=dry_run, file_lock=lock
    )
    # kept 为去重后视图（含「本来就无重复」）；冲突只报告不删条
    conflicts = detect_line_conflicts([*auto_kept, *prefs_kept])
    expired: list[ExpiredMemLine] = []
    misbucket: list[MisbucketHint] = []
    if getattr(s, "long_mem_p2b_audit_enabled", True):
        expire_days = int(getattr(s, "long_mem_expire_days", 30) or 0)
        expired = [
            *detect_expired_lines(
                auto_kept, source="auto", expire_days=expire_days, today=today
            ),
            *detect_expired_lines(
                prefs_kept,
                source="preferences",
                expire_days=expire_days,
                today=today,
            ),
        ]
        root = (
            workspace if workspace is not None else get_workspace_root(s)
        ).resolve()
        misbucket = detect_misbucket_prefs(
            prefs_kept, _load_agent_rule_lines(root)
        )
    return PruneAuditReport(
        dry_run=bool(dry_run),
        auto_removed=list(auto_rm),
        prefs_removed=list(prefs_rm),
        auto_kept=len(auto_kept),
        prefs_kept=len(prefs_kept),
        conflicts=conflicts,
        expired=expired,
        misbucket=misbucket,
        auto_rewritten=auto_rw,
        prefs_rewritten=prefs_rw,
    )
