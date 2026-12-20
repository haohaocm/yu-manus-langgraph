"""后台任务执行器。"""

from core import constants


def run_job(job):
    """执行 job()，失败时最多重试到 RETRY_LIMIT 次，返回 (结果, 尝试次数)。"""
    attempts = 0
    while True:
        attempts += 1
        try:
            return job(), attempts
        except Exception:  # noqa: BLE001
            if attempts >= constants.RETRY_LIMIT:
                raise
