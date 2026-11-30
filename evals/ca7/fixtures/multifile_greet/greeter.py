"""根据 config.json 打印问候（评测：需改 mode 与文案）。"""

import json
from pathlib import Path


def greet() -> str:
    """读取同目录 config.json 并返回问候语。"""
    cfg = json.loads(Path(__file__).with_name("config.json").read_text(encoding="utf-8"))
    return f"[{cfg['mode']}] {cfg['label']}"


if __name__ == "__main__":
    print(greet())
