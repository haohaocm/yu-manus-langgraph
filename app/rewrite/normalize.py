"""
QUERY-REWRITE：轻量 query 归一化（机械处理，不调 LLM）。

只做可复现的文本整理：空白、标点、常见口头前缀填料。
不做「中英统一成一种语言」、不做语义改写。
"""

from __future__ import annotations

import re
import unicodedata

# 连续空白 → 单空格
_WS_RE = re.compile(r"\s+")

# 全角标点 → 常见中文/半角统一（路径里的 / \ 不动）
_PUNCT_MAP = str.maketrans(
    {
        "！": "!",
        "？": "?",
        "；": ";",
        "：": ":",
        "，": ",",
        "。": ".",
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "「": '"',
        "」": '"',
        "『": '"',
        "』": '"',
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "\u3000": " ",  # 全角空格
    }
)

# 句首口头填料（可重复剥几层）
_LEADING_FILLER_RE = re.compile(
    r"^(?:"
    r"嗯+|呃+|额+|啊+|那个|就是说?|然后|我觉得|我想问一下|我想|"
    r"麻烦你|请你|拜托|不好意思|"
    r"hi[,!.\s]*|hello[,!.\s]*"
    r")[\s,，、.!。]*",
    re.IGNORECASE,
)

# 句尾客套
_TRAILING_POLITE_RE = re.compile(
    r"[\s,，]*("
    r"谢谢(?:你|您)?|感谢|拜托了|麻烦了|可以吗|行吗|哦|哈|"
    r"thanks|thx|please"
    r")[\s!！.。?？]*$",
    re.IGNORECASE,
)

# 末尾重复标点
_MULTI_PUNCT_RE = re.compile(r"([!?.])\1{1,}$")


def normalize_query(text: str) -> str:
    """
    对用户输入做机械归一化，返回干净字符串。

    步骤：NFKC → 标点映射 → 压缩空白 → 剥句首填料/句尾客套 → 收敛末尾重复标点。
    """
    raw = text or ""
    s = unicodedata.normalize("NFKC", raw)
    s = s.translate(_PUNCT_MAP)
    s = _WS_RE.sub(" ", s).strip()

    # 剥前缀填料（最多几轮，避免死循环）
    for _ in range(4):
        nxt = _LEADING_FILLER_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt

    s = _TRAILING_POLITE_RE.sub("", s).strip()
    s = _MULTI_PUNCT_RE.sub(r"\1", s).strip()
    s = _WS_RE.sub(" ", s).strip()
    return s
