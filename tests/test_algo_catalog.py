"""离线校验 evals/algo 目录：参考解对全部用例通过。"""

from __future__ import annotations

import copy

import pytest

from evals.algo.catalog import get_algo_catalog
from evals.algo.compare import compare_result
from evals.algo.solutions import get_entry


@pytest.mark.parametrize("case", get_algo_catalog(), ids=lambda c: c.id)
def test_algo_reference_solutions(case) -> None:
    """每道目录题：参考解跑完所有 cases（统一 compare_result）。"""
    fn = get_entry(case.entry)
    for args, expected in case.cases:
        call_args = copy.deepcopy(args)
        got = fn(*call_args)
        compare_result(got, expected, input_args=tuple(call_args))


def test_catalog_size_unique_ids_and_hard_count() -> None:
    """目录规模、id 唯一，且含足够 hard（Hot100 扩题后）。"""
    cats = get_algo_catalog()
    assert len(cats) >= 45
    ids = [c.id for c in cats]
    assert len(ids) == len(set(ids))
    hard = [c for c in cats if c.difficulty == "hard"]
    assert len(hard) >= 10
    entries = [c.entry for c in cats]
    assert len(entries) == len(set(entries))
