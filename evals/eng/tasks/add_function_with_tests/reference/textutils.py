"""文本小工具。"""

import re


def title_case(text):
    """每个单词首字母大写。"""
    return " ".join(w.capitalize() for w in text.split())


def slugify(text):
    """转成 URL 友好的 slug：小写、非字母数字连成单个 -、去首尾 -。"""
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
