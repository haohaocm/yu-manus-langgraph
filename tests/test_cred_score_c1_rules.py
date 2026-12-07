"""CRED-SCORE C1：规则打分纯函数。"""

from __future__ import annotations

from app.context.credibility import (
    format_cred_tag,
    score_retrieval_hit,
    score_retrieval_hits,
)
from app.search.hybrid import HybridHit


def test_workspace_high_relevance_is_high():
    """工作区路径 + 高相关度 → high。"""
    scored = score_retrieval_hit(
        {"path": "app/main.py", "score": 0.8},
        high_score_threshold=0.55,
    )
    assert scored.cred == "high"
    assert scored.reason == "workspace_high_relevance"
    assert format_cred_tag(scored) == "[cred=high]"


def test_low_relevance_is_low():
    """相关度过低 → low。"""
    scored = score_retrieval_hit(
        {"path": "app/x.py", "score": 0.05},
        low_score_threshold=0.15,
    )
    assert scored.cred == "low"
    assert scored.reason == "low_relevance"


def test_default_medium_when_mid_score():
    """中等相关度默认 medium（不误升 high）。"""
    scored = score_retrieval_hit(
        {"path": "docs/note.md", "score": 0.35},
        high_score_threshold=0.55,
        low_score_threshold=0.15,
    )
    assert scored.cred == "medium"
    assert scored.reason == "default_medium"


def test_source_allowlist_and_blocklist():
    """来源白名单升 high；黑名单压 low（优先于相关度）。"""
    allow = score_retrieval_hit(
        {"path": "x", "score": 0.1, "source": "cctv"},
        source_allowlist=["cctv"],
        low_score_threshold=0.15,
    )
    assert allow.cred == "high"
    assert allow.reason == "source_allowlist"

    block = score_retrieval_hit(
        {"path": "y", "score": 0.99, "source": "douyin-user"},
        source_blocklist=["douyin-user"],
        high_score_threshold=0.55,
    )
    assert block.cred == "low"
    assert block.reason == "source_blocklist"


def test_unknown_empty_path_and_source_is_low():
    """无路径无来源 → low（不明信源）。"""
    scored = score_retrieval_hit({"path": "", "score": 0.4})
    assert scored.cred == "low"
    assert scored.reason == "unknown_source"


def test_http_url_not_treated_as_workspace_high():
    """URL 路径即使高分也不走 workspace_high，落到 medium。"""
    scored = score_retrieval_hit(
        {"path": "https://example.com/a", "score": 0.9},
        high_score_threshold=0.55,
    )
    assert scored.cred == "medium"


def test_score_retrieval_hits_batch_and_hybrid_hit():
    """批量打分；兼容 HybridHit 对象。"""
    hit = HybridHit(
        chunk_id="c1",
        path="app/config.py",
        start_line=1,
        end_line=2,
        score=0.7,
        excerpt="x",
        bm25_raw=1.0,
        embedding_raw=0.5,
        bm25_norm=1.0,
        embedding_norm=0.5,
        alpha=0.5,
    )
    out = score_retrieval_hits([hit, {"path": "a.py", "score": 0.01}])
    assert len(out) == 2
    assert out[0].cred == "high"
    assert out[1].cred == "low"
    assert out[0].to_dict()["cred"] == "high"


def test_empty_hits():
    """空输入返回空列表。"""
    assert score_retrieval_hits(None) == []
    assert score_retrieval_hits([]) == []
