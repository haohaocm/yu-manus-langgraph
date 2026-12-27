"""CE-6 阶段 C：semantic_search 工具单测（离线隔离版 + 真 bge 集成版）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings, get_settings
from app.prompts import NEXT_STEP_PROMPT
from app.tools.loader import load_agent_tools
from app.tools.search_tools import (
    clear_search_index_cache,
    semantic_search,
    semantic_search_text,
)
from tests.conftest_embed import DeterministicTestEmbedder, require_bge_embedder


def _make_offline_workspace(tmp_path: Path) -> tuple[Settings, DeterministicTestEmbedder]:
    """在 tmp_path 构造独立测试语料与隔离索引目录，返回 (Settings, 固定向量 embedder)。"""
    get_settings.cache_clear()
    clear_search_index_cache()
    corpus = tmp_path / "artifacts" / "corpus"
    corpus.mkdir(parents=True)
    (corpus / "job_resume_tips.md").write_text(
        "# 简历技巧\n简历如何写出量化成果和可验证结果：用数据指标与对比前后结果证明贡献。\n",
        encoding="utf-8",
    )
    (corpus / "job_interview_guide.md").write_text(
        "# 技术面试\n技术面试算法准备：刷高频数据结构、动态规划与系统设计复盘。\n",
        encoding="utf-8",
    )
    (corpus / "job_offer_negotiation.md").write_text(
        "# Offer 谈薪\nOffer谈薪与签字费：对比总包结构、绩效系数和股票归属周期。\n",
        encoding="utf-8",
    )
    settings = Settings(
        workspace_root=str(tmp_path),
        search_mode="corpus",
        search_corpus_dir="artifacts/corpus",
        search_index_dir=str(tmp_path / "search_index"),
        embedding_backend="http",
        hybrid_alpha=0.5,
        mcp_enabled=False,
        emb_cache_enabled=False,
    )
    return settings, DeterministicTestEmbedder()


def test_c_t1_invoke_prints_scores(tmp_path: Path) -> None:
    """C-T1: 离线验证 semantic_search_text 返回 path=、score= 并命中目标文档。"""
    s, emb = _make_offline_workspace(tmp_path)
    query = "简历如何写出量化成果和可验证结果"
    out = semantic_search_text(query, top_k=5, rebuild=True, settings=s, embedder=emb)
    assert "error:" not in out
    assert "path=" in out
    assert "score=" in out
    assert "job_resume_tips.md" in out


def test_c_t2_loader_includes_tool(tmp_path: Path) -> None:
    """C-T2: load_agent_tools 包含 semantic_search 及核心工具。"""
    s, _ = _make_offline_workspace(tmp_path)
    names = {t.name for t in load_agent_tools(s, persist_long_results=False)}
    assert "semantic_search" in names
    assert {"list_dir", "read_file", "grep", "terminate"} <= names


def test_c_t3_paths_in_workspace(tmp_path: Path) -> None:
    """C-T3: 返回路径严格位于工作区 corpus 内且无 ../ 逃逸。"""
    s, emb = _make_offline_workspace(tmp_path)
    out = semantic_search_text("技术面试算法准备", top_k=5, rebuild=True, settings=s, embedder=emb)
    assert "error:" not in out
    assert "../" not in out
    assert "path=artifacts/corpus/" in out or "hits=0" in out


def test_c_t4_no_hits_friendly(tmp_path: Path) -> None:
    """C-T4: 乱码 query 返回友好结果（禁止 error:/Traceback，修复旧版 or 假绿断言）。"""
    s, emb = _make_offline_workspace(tmp_path)
    out = semantic_search_text("zzzzqwertyuiopasdfgh", top_k=3, rebuild=True, settings=s, embedder=emb)
    assert "error:" not in out
    assert "Traceback" not in out
    assert "semantic_search" in out


def test_empty_query(tmp_path: Path) -> None:
    """空白 query 返回规范错误文本。"""
    s, emb = _make_offline_workspace(tmp_path)
    out = semantic_search_text("  ", settings=s, embedder=emb)
    assert out.startswith("semantic_search: error:")


def test_empty_workspace_returns_zero_hits_without_error(tmp_path: Path) -> None:
    """空工作区调 semantic_search_text 应返回 hits=0，不触发 dim unknown 错误。"""
    get_settings.cache_clear()
    clear_search_index_cache()
    s = Settings(
        workspace_root=str(tmp_path),
        search_mode="workspace",
        search_index_dir=str(tmp_path / "idx"),
        embedding_backend="http",
        embedding_base_url="http://127.0.0.1:19999/v1",
        embedding_timeout=1.0,
        emb_cache_enabled=False,
    )
    out = semantic_search_text("anything", top_k=3, rebuild=True, settings=s)
    assert "error:" not in out
    assert "hits=0" in out


def test_prompt_mentions_semantic_search() -> None:
    """NEXT_STEP_PROMPT 引导中包含 semantic_search。"""
    assert "semantic_search" in NEXT_STEP_PROMPT


def test_tool_decorator_invoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """离线隔离验证 @tool 装饰器调用：注入临时工作区与固定向量，不读取本机 .env 工作区。"""
    _, emb = _make_offline_workspace(tmp_path)
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("SEARCH_MODE", "corpus")
    monkeypatch.setenv("SEARCH_CORPUS_DIR", "artifacts/corpus")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(tmp_path / "search_index"))
    monkeypatch.setattr("app.tools.search_tools.get_embedder", lambda settings=None: emb)
    get_settings.cache_clear()
    clear_search_index_cache()

    text = semantic_search.invoke(
        {"query": "Offer谈薪与签字费", "top_k": 3, "rebuild": True}
    )
    assert "error:" not in text
    assert "score=" in text
    assert "job_offer_negotiation.md" in text


@pytest.mark.integration
def test_c_live_bge_invoke(tmp_path: Path) -> None:
    """集成测试：用真实 bge 对仓库 corpus 运行 semantic_search_text（索引目录隔离到 tmp_path）。"""
    emb = require_bge_embedder()
    clear_search_index_cache()
    s = Settings(
        workspace_root=".",
        search_mode="corpus",
        search_index_dir=str(tmp_path / "live_index"),
        embedding_backend="http",
        hybrid_alpha=0.5,
        mcp_enabled=False,
    )
    out = semantic_search_text(
        "简历如何写出量化成果和可验证结果",
        top_k=5,
        rebuild=True,
        settings=s,
        embedder=emb,
    )
    assert "error:" not in out
    assert "path=" in out and "score=" in out
