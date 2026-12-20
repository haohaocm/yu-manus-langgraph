"""极简 API 客户端（只组装请求，不真正联网）。"""

import json


def load_config(path):
    """读取 JSON 配置，返回 {'base_url', 'retries'}；retries 缺省为 1。"""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    return {
        "base_url": raw["base_url"].rstrip("/"),
        "retries": int(raw.get("retries", 1)),
    }


def build_request(config, path):
    """按配置组装请求描述字典。"""
    return {
        "url": f"{config['base_url']}/{path.lstrip('/')}",
        "retries": config["retries"],
    }
