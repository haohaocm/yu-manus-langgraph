"""IDX-WS S1：search scope 配置解析与 ignore / 上限。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.search.scope import (
    SearchScopeError,
    ensure_chunk_budget,
    ignore_dir_names,
    is_file_within_size_limit,
    normalize_search_mode,
    parse_csv_list,
    path_has_ignored_dir,
    search_glob_patterns,
    should_skip_directory,
)


def test_parse_csv_list_trims_and_skips_empty() -> None:
    assert parse_csv_list(" a, b ,,c ") == ("a", "b", "c")
    assert parse_csv_list("") == ()
    assert parse_csv_list(None) == ()


def test_normalize_search_mode_default_and_invalid() -> None:
    assert normalize_search_mode(Settings(search_mode="workspace")) == "workspace"
    assert normalize_search_mode(Settings(search_mode="CORPUS")) == "corpus"
    with pytest.raises(SearchScopeError, match="invalid search_mode"):
        normalize_search_mode(Settings(search_mode="all"))


def test_ignore_dir_names_contains_venv() -> None:
    names = ignore_dir_names(Settings())
    assert ".venv" in names
    assert "node_modules" in names
    assert ".git" in names


def test_path_has_ignored_dir_and_should_skip(tmp_path: Path) -> None:
    settings = Settings()
    nested = tmp_path / "src" / ".venv" / "lib"
    nested.mkdir(parents=True)
    assert path_has_ignored_dir(nested.relative_to(tmp_path), ignore_dir_names(settings))
    assert should_skip_directory(tmp_path / ".venv", settings)
    assert not should_skip_directory(tmp_path / "src", settings)


def test_default_ignore_includes_eval_and_pytest_temp() -> None:
    """默认黑名单含评测副本目录与 pytest 临时目录通配项。"""
    names = ignore_dir_names(Settings())
    assert "eval_eng_runs" in names
    assert "pytest-of-*" in names


def test_wildcard_ignore_matches_dir_name(tmp_path: Path) -> None:
    """通配项按单层目录名匹配：pytest-of-任意用户名都跳过，相似名不误伤。"""
    settings = Settings(search_ignore_dirs="pytest-of-*")
    ignore = ignore_dir_names(settings)
    assert path_has_ignored_dir(Path("pytest-of-alice") / "pytest-1" / "x.py", ignore)
    assert not path_has_ignored_dir(Path("app") / "main.py", ignore)
    assert should_skip_directory(tmp_path / "pytest-of-bob", settings)
    assert not should_skip_directory(tmp_path / "my-pytest-of-notes", settings)
    assert not should_skip_directory(tmp_path / "pytest", settings)


def test_chunk_workspace_skips_eval_runs_and_pytest_temp(tmp_path: Path) -> None:
    """整仓切块不产出 eval_eng_runs/、pytest-of-*/ 下的块，正常源码照常切。"""
    from app.search.chunking import chunk_workspace

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    run_dir = tmp_path / "artifacts" / "eval_eng_runs" / "task_1"
    run_dir.mkdir(parents=True)
    (run_dir / "lru.py").write_text("class LRU:\n    pass\n", encoding="utf-8")
    tmp_dir = tmp_path / "pytest-of-hhcm" / "pytest-9"
    tmp_dir.mkdir(parents=True)
    (tmp_dir / "t.py").write_text("x = 1\n", encoding="utf-8")

    chunks = chunk_workspace(settings=Settings(search_chunk_mode="line"), workspace=tmp_path)
    paths = {c.path for c in chunks}
    assert paths == {"app/main.py"}


def test_default_max_chunks_is_20000() -> None:
    """整仓块数上限默认 20000（排除临时副本后给真实项目留余量）。"""
    assert Settings().search_max_chunks == 20000


def test_search_glob_patterns_default_includes_py() -> None:
    globs = search_glob_patterns(Settings())
    assert "*.py" in globs
    assert "*.md" in globs


def test_is_file_within_size_limit_skips_large(tmp_path: Path) -> None:
    small = tmp_path / "ok.py"
    small.write_bytes(b"x" * 100)
    big = tmp_path / "big.py"
    big.write_bytes(b"y" * 1000)
    settings = Settings(search_max_file_bytes=500)
    assert is_file_within_size_limit(small, settings) is True
    assert is_file_within_size_limit(big, settings) is False


def test_ensure_chunk_budget_raises_when_over() -> None:
    settings = Settings(search_max_chunks=10)
    ensure_chunk_budget(10, settings)  # equal OK
    with pytest.raises(SearchScopeError, match="search_max_chunks"):
        ensure_chunk_budget(11, settings)
