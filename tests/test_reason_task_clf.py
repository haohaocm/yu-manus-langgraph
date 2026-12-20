"""REASON-TASK T0：任务类型规则分类 + 图节点写入 state。"""

from __future__ import annotations

from langchain_core.messages import HumanMessage

from app.graph.nodes import make_task_clf_node
from app.reason_task import TaskType, classify_task_type


def test_classify_qa_explain():
    """解释类 → qa。"""
    v = classify_task_type("请解释一下什么是 checkpoint")
    assert v.task_type == TaskType.QA


def test_classify_greeting_is_qa():
    """寒暄 → qa。"""
    v = classify_task_type("你好")
    assert v.task_type == TaskType.QA


def test_classify_edit_implement():
    """落地改码 → edit。"""
    v = classify_task_type("请实现两数之和并写到 outputs/two_sum.py")
    assert v.task_type == TaskType.EDIT


def test_classify_edit_fix_and_write():
    """修复 / 写文件 → edit。"""
    assert classify_task_type("修复登录空指针").task_type == TaskType.EDIT
    assert classify_task_type("用 write_file 写入 hello.txt").task_type == TaskType.EDIT


def test_classify_explore():
    """看看目录 / 找出用法 → explore。"""
    assert classify_task_type("看看目录里有哪些文件").task_type == TaskType.EXPLORE
    assert classify_task_type("找出 plan_clf 的用法").task_type == TaskType.EXPLORE


def test_classify_howto_is_qa_not_edit():
    """如何实现（讲解）不当成改码。"""
    v = classify_task_type("如何实现一个 LRU 缓存")
    assert v.task_type == TaskType.QA


def test_classify_default_general():
    """无强信号 → general。"""
    v = classify_task_type("今天把这件事推进一下")
    assert v.task_type == TaskType.GENERAL
    v2 = classify_task_type("")
    assert v2.task_type == TaskType.GENERAL


def test_task_clf_node_writes_state():
    """节点把类型写入 state，并打 step_logs。"""
    node = make_task_clf_node()
    out = node(
        {
            "messages": [HumanMessage(content="请修复空指针")],
            "query_rewrite_text": "请修复空指针",
            "step_logs": [],
        }
    )
    assert out["task_type"] == "edit"
    assert out["task_type_reason"]
    assert out["task_type_source"] == "rules"
    assert "task_clf" in out["step_logs"][-1]
    assert "type=edit" in out["step_logs"][-1]
