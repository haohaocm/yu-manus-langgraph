import json

from client import build_request, load_config


def test_config_file_has_timeout():
    with open("config.json", encoding="utf-8") as f:
        assert json.load(f)["timeout"] == 10


def test_load_config_reads_timeout():
    cfg = load_config("config.json")
    assert cfg["timeout"] == 10
    assert cfg["retries"] == 3


def test_load_config_default_timeout(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"base_url": "http://x/"}), encoding="utf-8")
    cfg = load_config(str(p))
    assert cfg["timeout"] == 5
    assert cfg["retries"] == 1
    assert cfg["base_url"] == "http://x"


def test_build_request_has_timeout():
    req = build_request({"base_url": "http://x", "retries": 2, "timeout": 7}, "/users")
    assert req == {"url": "http://x/users", "retries": 2, "timeout": 7}
