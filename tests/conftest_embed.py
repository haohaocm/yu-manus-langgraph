"""EMB 测试辅助（S0-T1）：离线固定向量与显式真实服务集成探针。

- 离线单测使用 ``DeterministicTestEmbedder``（确定性固定向量，无网络、不读外部缓存）。
- 真实外部服务集成测试（``@pytest.mark.integration``）：
  - 未显式开启 ``RUN_INTEGRATION=1`` 时，调用 ``pytest.skip`` 并列出缺失的外部依赖原因；
  - 显式开启 ``RUN_INTEGRATION=1`` 时，若目标服务不可达或配置缺失，直接 ``pytest.fail`` 报错（禁止静默跳过或退回 stub）。
"""

from __future__ import annotations

import hashlib
import math
import os
import re

import pytest

from app.config import Settings
from app.search.embed import EmbeddingError, HttpOpenAIEmbedder, get_embedder

_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")


def integration_enabled() -> bool:
    """判断是否显式启用了真实外部服务集成测试（环境变量 ``RUN_INTEGRATION`` 为 1/true/yes）。"""
    return (os.environ.get("RUN_INTEGRATION") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def require_integration(dep_desc: str) -> None:
    """集成测试前置闸门：未开启 ``RUN_INTEGRATION=1`` 时跳过并说明缺失的外部依赖。"""
    if not integration_enabled():
        pytest.skip(f"integration disabled (requires {dep_desc}; set RUN_INTEGRATION=1)")


class DeterministicTestEmbedder:
    """离线单测用确定性固定向量 embedder（不联网、不读磁盘缓存、跨进程哈希稳定）。

    基于英文词、中文单字与相邻双字组合做 SHA-256 映射到固定维度并做 L2 归一化，
    使词汇接近的文本拥有更高余弦相似度，便于离线验证检索与排序逻辑。
    """

    def __init__(self, dim: int = 64, name: str = "offline:deterministic-64") -> None:
        self.dim = int(dim)
        self.name = name

    def _bucket(self, token: str) -> int:
        """用 SHA-256 把词项稳定映射到 ``[0, dim)``，避免 Python PYTHONHASHSEED 抖动。"""
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        return int.from_bytes(digest[:4], "big") % self.dim

    def _vec(self, text: str) -> list[float]:
        """将单段文本转为 L2 归一化固定维向量。"""
        v = [0.0] * self.dim
        tokens = _TOKEN_RE.findall((text or "").lower())
        if not tokens:
            v[0] = 1.0
            return v
        for tok in tokens:
            v[self._bucket(tok)] += 1.0
        for i in range(len(tokens) - 1):
            v[self._bucket(tokens[i] + "|" + tokens[i + 1])] += 1.5
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        """批量生成确定性向量；保持与真实 embedder 一致的空列表 / 空白输入校验。"""
        if not texts:
            raise EmbeddingError("embed() called with empty list")
        out: list[list[float]] = []
        for t in texts:
            if not isinstance(t, str) or not t.strip():
                raise EmbeddingError("embed() item is empty/blank")
            out.append(self._vec(t))
        return out

    def ping(self) -> dict[str, object]:
        """离线探活返回固定成功状态。"""
        return {"ok": True, "backend": self.name, "dim": self.dim}


def require_bge_embedder() -> HttpOpenAIEmbedder:
    """真 bge 集成探针：未启用 ``RUN_INTEGRATION=1`` 时跳过并说明原因；显式启用但 bge 不可达时直接失败。"""
    require_integration("bge-m3 embedding server on http://127.0.0.1:18001/v1")
    settings = Settings(embedding_backend="http", workspace_root=".")
    try:
        emb = get_embedder(settings)
    except EmbeddingError as exc:
        pytest.fail(f"EMB integration requires bge (tunnel 18001->8001): {exc}")
    ping = emb.ping()
    if not ping.get("ok"):
        pytest.fail(
            "EMB integration requires open tunnel 18001->8001 and running bge. "
            f"detail={ping.get('detail')}"
        )
    return emb
