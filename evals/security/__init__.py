"""S1-T5（EVAL-PROD）：生产安全回归门禁包。"""

from __future__ import annotations

__all__ = [
    "SecurityCheckOutcome",
    "SecuritySuiteReport",
    "evaluate_security_outcomes",
    "run_prod_security_suite",
]


def __getattr__(name: str):
    """按需转发门禁符号，避免 ``python -m evals.security.prod_security_suite`` 出现 runpy 重复加载告警。"""
    if name in __all__:
        from evals.security import prod_security_suite as _mod

        return getattr(_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
