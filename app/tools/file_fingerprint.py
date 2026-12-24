"""RBE-STALE：文件内容指纹（整文件字节 sha256 前 12 位），供读 / 写工具结果携带、守卫比对是否过期。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

FINGERPRINT_LEN = 12
# 工具结果里的指纹字段：`sha=xxxxxxxxxxxx`
SHA_FIELD_RE = re.compile(r"\bsha=([0-9a-f]{%d})\b" % FINGERPRINT_LEN)


def fingerprint_bytes(raw: bytes) -> str:
    """对文件字节算内容指纹（sha256 十六进制前 12 位）。"""
    return hashlib.sha256(raw).hexdigest()[:FINGERPRINT_LEN]


def fingerprint_file(path: Path) -> str | None:
    """读取文件并返回内容指纹；不存在、不是文件或读失败时返回 ``None``。"""
    try:
        if not path.is_file():
            return None
        return fingerprint_bytes(path.read_bytes())
    except OSError:
        return None


def parse_sha_field(text: str) -> str | None:
    """从工具结果文本首行解析 ``sha=`` 指纹；没有则返回 ``None``。"""
    first = str(text or "").lstrip().split("\n", 1)[0]
    m = SHA_FIELD_RE.search(first)
    return m.group(1) if m else None


__all__ = ["FINGERPRINT_LEN", "fingerprint_bytes", "fingerprint_file", "parse_sha_field"]
