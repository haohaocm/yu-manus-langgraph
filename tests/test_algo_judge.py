"""独立判题：参考解应过；错解 / 缺文件应失败。"""

from __future__ import annotations

from pathlib import Path

from evals.algo.judge import judge_callable, judge_file, judge_reference
from evals.algo.catalog import get_algo_catalog
from evals.algo.solutions import get_entry


def test_judge_reference_two_sum_passes() -> None:
    """参考解经 judge_reference 应通过。"""
    r = judge_reference("two_sum")
    assert r.passed, r.summary()


def test_judge_wrong_callable_fails() -> None:
    """故意错解应被判失败。"""
    case = next(c for c in get_algo_catalog() if c.id == "two_sum")

    def bad(nums, target):  # noqa: ANN001
        return [0, 0]

    r = judge_callable(bad, case)
    assert not r.passed
    assert r.failures


def test_judge_file_right_and_wrong(tmp_path: Path) -> None:
    """落盘文件：正确实现 pass，错误实现 fail，缺函数 load_error。"""
    good = tmp_path / "two_sum.py"
    good.write_text(
        "def two_sum(nums, target):\n"
        "    seen = {}\n"
        "    for i, x in enumerate(nums):\n"
        "        if target - x in seen:\n"
        "            return [seen[target - x], i]\n"
        "        seen[x] = i\n"
        "    raise ValueError('no')\n",
        encoding="utf-8",
    )
    assert judge_file(good, "two_sum").passed

    bad = tmp_path / "two_sum_bad.py"
    bad.write_text(
        "def two_sum(nums, target):\n    return [0, 1]\n",
        encoding="utf-8",
    )
    r_bad = judge_file(bad, "two_sum")
    assert not r_bad.passed

    empty = tmp_path / "empty.py"
    empty.write_text("x = 1\n", encoding="utf-8")
    r_miss = judge_file(empty, "two_sum")
    assert not r_miss.passed
    assert r_miss.load_error


def test_judge_special_set_eq_and_anagrams() -> None:
    """special 标记题也能用参考解经 judge 通过（不再跳过）。"""
    assert judge_reference("intersection_two_arrays").passed
    assert judge_reference("group_anagrams").passed


def test_all_catalog_via_judge_reference() -> None:
    """全目录参考解经独立判题全绿。"""
    for c in get_algo_catalog():
        r = judge_reference(c.id)
        assert r.passed, r.summary()
        # 顺带确认 entry 可取
        assert callable(get_entry(c.entry))
