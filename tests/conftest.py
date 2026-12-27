"""全局测试夹具：默认关闭 checkpoint，避免污染仓库 SQLite、拖慢单测。"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.graph.checkpointing import reset_checkpointer_singleton_for_tests
from app.tasks.store import reset_task_store_singleton_for_tests


@pytest.fixture(autouse=True)
def _disable_checkpoint_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path_factory):
    # 默认关 checkpointer / HITL；TaskStore 仍写入临时库，避免污染仓库 manus.sqlite
    # HITL 单测需自行 monkeypatch HITL_ENABLED=true 且开 checkpoint
    # 产品默认 QUERY_REWRITE_ENABLED=true；单测默认关，避免 ScriptedChatModel 多耗一条改写回复
    # QUERY-REWRITE 单测需自行 monkeypatch 为 true
    monkeypatch.setenv("CHECKPOINT_ENABLED", "false")
    monkeypatch.setenv("HITL_ENABLED", "false")
    monkeypatch.setenv("QUERY_REWRITE_ENABLED", "false")
    # 产品默认 TASK_CLF_MODE=hybrid（低置信会调模型）；单测默认仅规则，混合分类单测自行改回
    monkeypatch.setenv("TASK_CLF_MODE", "rules")
    # 离线单测默认关闭磁盘向量缓存，避免混用本机真实 bge 缓存向量
    monkeypatch.setenv("EMB_CACHE_ENABLED", "false")
    task_db = tmp_path_factory.mktemp("tasks") / "test_tasks.sqlite"
    monkeypatch.setenv("CHECKPOINT_SQLITE_PATH", str(task_db))
    get_settings.cache_clear()
    reset_checkpointer_singleton_for_tests()
    reset_task_store_singleton_for_tests()
    yield
    reset_checkpointer_singleton_for_tests()
    reset_task_store_singleton_for_tests()
    get_settings.cache_clear()
