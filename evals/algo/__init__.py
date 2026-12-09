"""算法题评测包：catalog + 参考解 + 独立判题；供 pytest / DOGFOOD。"""

from evals.algo.catalog import AlgoCase, get_algo_catalog
from evals.algo.judge import JudgeReport, judge_file, judge_reference

__all__ = [
    "AlgoCase",
    "get_algo_catalog",
    "JudgeReport",
    "judge_file",
    "judge_reference",
]
