"""
EVAL-ENG 题目定义与加载。

每题一个目录 ``evals/eng/tasks/<id>/``：

- ``task.json``：题面与判分规则（字段见 ``EngTask``）
- ``repo/``：初始小仓库，评测时整体拷进临时工作区
- ``hidden_tests/``：隐藏验收测试，Agent 跑完后才拷入 ``_eval_hidden/`` 执行
- ``reference/``：参考答案文件（覆盖到 repo 上），供 ``--dry-ref`` 自检判分器
- ``mutants/``（可选）：埋 bug 的变体，用于「写测试」题检验测试是否有效
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TASKS_DIR = Path(__file__).resolve().parent / "tasks"


@dataclass
class EngTask:
    """单道工程题的元数据与判分规则。"""

    id: str
    title: str
    difficulty: str
    category: str
    prompt: str
    dir: Path
    max_steps: int = 20
    # 不得改动的文件（相对仓库根）；"*" 表示整个仓库都不许改
    forbidden_changes: list[str] = field(default_factory=list)
    # 不得出现的正则：[{"glob": "**/*.py", "pattern": "get_usr\\b"}]
    forbidden_patterns: list[dict[str, str]] = field(default_factory=list)
    # 必须存在的文件
    required_files: list[str] = field(default_factory=list)
    # 必须包含指定文本的文件：[{"path": "README.md", "text": "discount_code"}]
    file_contains: list[dict[str, str]] = field(default_factory=list)
    # 最终答复必须包含的关键词（大小写不敏感）
    answer_keywords: list[str] = field(default_factory=list)
    # Agent 自己写的测试路径：跑完后必须通过
    agent_tests: list[str] = field(default_factory=list)
    # 变体检验：{"target": "intervals.py", "min_killed": 3}，变体放在 mutants/
    mutant_check: dict[str, Any] = field(default_factory=dict)
    # dry-ref 模式下代替 Agent 的最终答复
    reference_answer: str = ""

    @property
    def repo_dir(self) -> Path:
        """初始仓库目录。"""
        return self.dir / "repo"

    @property
    def hidden_tests_dir(self) -> Path:
        """隐藏验收测试目录（可能不存在，如纯问答题）。"""
        return self.dir / "hidden_tests"

    @property
    def reference_dir(self) -> Path:
        """参考答案目录（可能不存在，如纯问答题）。"""
        return self.dir / "reference"

    @property
    def mutants_dir(self) -> Path:
        """埋 bug 变体目录（仅写测试题使用）。"""
        return self.dir / "mutants"


def _load_task(task_dir: Path) -> EngTask:
    """从 ``task.json`` 构造 ``EngTask``；缺少必填字段时抛 ``KeyError``。"""
    raw = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    known = set(EngTask.__dataclass_fields__) - {"dir"}
    extra = set(raw) - known
    if extra:
        raise ValueError(f"{task_dir.name}/task.json 含未知字段: {sorted(extra)}")
    task = EngTask(dir=task_dir, **raw)
    if task.id != task_dir.name:
        raise ValueError(f"task.json id={task.id!r} 与目录名 {task_dir.name!r} 不一致")
    return task


def load_tasks(ids: list[str] | None = None) -> list[EngTask]:
    """
    加载题库，按 id 排序。

    ``ids`` 非空时只返回指定题；有未知 id 时抛 ``ValueError``。
    """
    all_tasks = {
        d.name: _load_task(d)
        for d in sorted(TASKS_DIR.iterdir())
        if d.is_dir() and (d / "task.json").is_file()
    }
    if not ids:
        return list(all_tasks.values())
    missing = [i for i in ids if i not in all_tasks]
    if missing:
        raise ValueError(f"未知题目: {missing}；可选: {sorted(all_tasks)}")
    return [all_tasks[i] for i in ids]
