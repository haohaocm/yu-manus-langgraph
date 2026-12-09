"""
独立判题：加载 Agent 写出的模块，用 catalog 全用例验真。

验收标准是对照标准答案（规范化比较），不是 Agent 自己 print('OK')。
"""

from __future__ import annotations

import copy
import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from evals.algo.catalog import AlgoCase, get_algo_catalog
from evals.algo.compare import compare_result


@dataclass
class CaseFailure:
    """单条用例失败详情。"""

    index: int
    args: tuple[Any, ...]
    expected: Any
    got: Any | None
    error: str


@dataclass
class JudgeReport:
    """一道题的判题报告。"""

    case_id: str
    entry: str
    path: str
    passed: bool
    total: int = 0
    failures: list[CaseFailure] = field(default_factory=list)
    load_error: str = ""

    def summary(self) -> str:
        """一行摘要。"""
        if self.load_error:
            return f"FAIL {self.case_id}: load_error={self.load_error}"
        if self.passed:
            return f"PASS {self.case_id}: {self.total}/{self.total}"
        return f"FAIL {self.case_id}: {self.total - len(self.failures)}/{self.total} ok; first={self.failures[0].error if self.failures else ''}"


def _catalog_by_id(case_id: str) -> AlgoCase:
    """按 id 取目录题。"""
    for c in get_algo_catalog():
        if c.id == case_id:
            return c
    raise KeyError(f"unknown algo case id: {case_id}")


def load_entry_from_file(path: Path | str, entry: str) -> Callable[..., Any]:
    """
    从 Python 文件动态加载名为 entry 的函数。

    仅用于判题；模块名带路径哈希避免冲突。
    """
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(str(p))
    if p.suffix != ".py":
        raise ValueError(f"expect .py file, got {p}")
    mod_name = f"_algo_judge_{p.stem}_{abs(hash(str(p))) % 10**8}"
    spec = importlib.util.spec_from_file_location(mod_name, p)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {p}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:  # noqa: BLE001
        sys.modules.pop(mod_name, None)
        raise ImportError(f"exec failed: {exc}") from exc
    fn = getattr(mod, entry, None)
    if not callable(fn):
        raise AttributeError(f"module missing callable {entry!r}")
    return fn


def judge_callable(fn: Callable[..., Any], case: AlgoCase) -> JudgeReport:
    """对已加载函数跑完 case.cases。"""
    failures: list[CaseFailure] = []
    total = len(case.cases)
    for i, (args, expected) in enumerate(case.cases):
        call_args = copy.deepcopy(args)
        try:
            got = fn(*call_args)
            compare_result(got, expected, input_args=tuple(call_args))
        except AssertionError as exc:
            failures.append(
                CaseFailure(
                    index=i,
                    args=args,
                    expected=expected,
                    got=locals().get("got"),
                    error=str(exc) or "assertion failed",
                )
            )
        except Exception as exc:  # noqa: BLE001
            failures.append(
                CaseFailure(
                    index=i,
                    args=args,
                    expected=expected,
                    got=None,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
    return JudgeReport(
        case_id=case.id,
        entry=case.entry,
        path="",
        passed=not failures,
        total=total,
        failures=failures,
    )


def judge_file(path: Path | str, case_id: str) -> JudgeReport:
    """
    加载 path 中的 entry 函数，用 catalog[case_id] 全用例判题。

    路径约定：Agent 应写到 outputs/{entry}.py。
    """
    case = _catalog_by_id(case_id)
    p = Path(path)
    try:
        fn = load_entry_from_file(p, case.entry)
    except Exception as exc:  # noqa: BLE001
        return JudgeReport(
            case_id=case.id,
            entry=case.entry,
            path=str(p),
            passed=False,
            total=len(case.cases),
            load_error=str(exc),
        )
    report = judge_callable(fn, case)
    report.path = str(p)
    return report


def judge_reference(case_id: str) -> JudgeReport:
    """用本包参考解判题（应恒过）。"""
    from evals.algo.solutions import get_entry

    case = _catalog_by_id(case_id)
    fn = get_entry(case.entry)
    report = judge_callable(fn, case)
    report.path = f"<reference:{case.entry}>"
    return report
