"""S2-T7（IMG-EVAL）：12 题多模态截图任务集与离线安全评测包。"""

from __future__ import annotations

__all__ = [
    "IMAGE_DATA_ISOLATION_GUARD",
    "SCREENSHOT_EVAL_TASKS",
    "ScreenshotEvalOutcome",
    "ScreenshotEvalReport",
    "ScreenshotEvalTask",
    "run_screenshot_eval_offline",
    "run_screenshot_fix_demo",
]


def __getattr__(name: str):
    """惰性转发，避免 ``python -m evals.multimodal.runner`` 触发 runpy 重复导入警告。"""
    if name in ("SCREENSHOT_EVAL_TASKS", "ScreenshotEvalTask"):
        from evals.multimodal import tasks as _t

        return getattr(_t, name)
    if name in __all__:
        from evals.multimodal import runner as _r

        return getattr(_r, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
