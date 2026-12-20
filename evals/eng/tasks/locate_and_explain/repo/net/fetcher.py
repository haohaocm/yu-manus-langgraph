"""HTTP 抓取（示意，不真正联网）。"""

from core.constants import BACKOFF_SECONDS, RETRY_LIMIT, USER_AGENT


def fetch(url, attempt_fn):
    """最多重试 RETRY_LIMIT 次调用 attempt_fn(url)，成功即返回结果。"""
    last_error = None
    for _ in range(RETRY_LIMIT):
        try:
            return attempt_fn(url, headers={"User-Agent": USER_AGENT})
        except IOError as exc:
            last_error = exc
            _ = BACKOFF_SECONDS
    raise RuntimeError(f"failed after retries: {last_error}")
