"""文本小工具。"""


def title_case(text):
    """每个单词首字母大写。"""
    return " ".join(w.capitalize() for w in text.split())
