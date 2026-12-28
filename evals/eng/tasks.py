"""
EVAL-ENG 题目定义与加载（支持 S5-T0 分层冻结题库）。

目录分层：
- ``evals/eng/tasks/<id>/``：原 12 道合成回归题（``suite="regression"``，默认）；
- ``evals/eng/frozen_tasks/<id>/``：S5-T0 冻结工程题（``suite="frozen"``，题目包内不含参考答案与 git 历史）；
- ``evals/eng/holdout_tasks/<id>/``：独立保留集（``suite="holdout"``，与 frozen 按仓库名严格去重）；
- ``evals/eng/reference_patches/<id>/``：与冻结/保留题目包物理隔离的参考补丁目录。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_ENG_ROOT = Path(__file__).resolve().parent
TASKS_DIR = _ENG_ROOT / "tasks"
FROZEN_TASKS_DIR = _ENG_ROOT / "frozen_tasks"
HOLDOUT_TASKS_DIR = _ENG_ROOT / "holdout_tasks"
REFERENCE_PATCHES_DIR = _ENG_ROOT / "reference_patches"

SUITE_DIRS: dict[str, Path] = {
    "regression": TASKS_DIR,
    "frozen": FROZEN_TASKS_DIR,
    "holdout": HOLDOUT_TASKS_DIR,
}

# 导出对外安全题目包时必须剔除的字段（防泄露隐藏判分规则与参考答复）
_HIDDEN_TASK_FIELDS = frozenset(
    {
        "forbidden_changes",
        "forbidden_patterns",
        "required_files",
        "file_contains",
        "answer_keywords",
        "agent_tests",
        "mutant_check",
        "reference_answer",
    }
)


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
    # S5-T0 EVAL-EXPAND：分层来源、仓库与冻结环境元数据（对原 12 题全量可选兼容）
    suite: str = "regression"
    repo_name: str = ""
    license: str = ""
    pre_fix_commit: str = ""
    python_version: str = ">=3.11"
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
    # 物理隔离的参考补丁路径（frozen / holdout 题库专用，不放入题目包）
    reference_patch_dir: Path | None = None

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
        """参考答案/补丁目录：优先物理隔离的 ``reference_patch_dir``，否则回退同目录 ``reference/``。"""
        if self.reference_patch_dir is not None:
            return self.reference_patch_dir
        return self.dir / "reference"

    @property
    def mutants_dir(self) -> Path:
        """埋 bug 变体目录（仅写测试题使用）。"""
        return self.dir / "mutants"


def _load_task(task_dir: Path, *, default_suite: str = "regression") -> EngTask:
    """从 ``task.json`` 构造 ``EngTask``；缺少必填字段或存在未知字段时抛错。"""
    raw = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    known = set(EngTask.__dataclass_fields__) - {"dir", "reference_patch_dir"}
    extra = set(raw) - known
    if extra:
        raise ValueError(f"{task_dir.name}/task.json 含未知字段: {sorted(extra)}")
    raw.setdefault("suite", default_suite)
    patch_dir = REFERENCE_PATCHES_DIR / task_dir.name
    ref_patch = patch_dir if patch_dir.is_dir() else None
    task = EngTask(dir=task_dir, reference_patch_dir=ref_patch, **raw)
    if task.id != task_dir.name:
        raise ValueError(f"task.json id={task.id!r} 与目录名 {task_dir.name!r} 不一致")
    return task


def _scan_suite_dir(suite_name: str, base_dir: Path) -> dict[str, EngTask]:
    """扫描单个题集目录下的全部题目。目录不存在时返回空字典。"""
    if not base_dir.is_dir():
        return {}
    return {
        d.name: _load_task(d, default_suite=suite_name)
        for d in sorted(base_dir.iterdir())
        if d.is_dir() and (d / "task.json").is_file()
    }


def load_tasks(
    ids: list[str] | None = None,
    *,
    suite: str = "regression",
) -> list[EngTask]:
    """
    加载题库，按 id 排序。

    - ``suite="regression"``（默认）：仅加载原 12 道回归题，保持历史测试兼容；
    - ``suite="frozen"``：加载 S5-T0 冻结工程题；
    - ``suite="holdout"``：加载独立保留集；
    - ``suite="all"``：合并加载全部题集（禁止跨题集重名 id）。
    ``ids`` 非空时只返回指定题；有未知 id 时抛 ``ValueError``。
    """
    norm = (suite or "regression").strip().lower()
    if norm == "all":
        all_tasks: dict[str, EngTask] = {}
        for s_name, s_dir in SUITE_DIRS.items():
            found = _scan_suite_dir(s_name, s_dir)
            overlap = set(all_tasks) & set(found)
            if overlap:
                raise ValueError(f"跨题集存在重复题目 id: {sorted(overlap)}")
            all_tasks.update(found)
    elif norm in SUITE_DIRS:
        all_tasks = _scan_suite_dir(norm, SUITE_DIRS[norm])
    else:
        raise ValueError(f"未知题集 suite={suite!r}；可选: {sorted([*SUITE_DIRS, 'all'])}")

    if not ids:
        return [all_tasks[k] for k in sorted(all_tasks)]
    missing = [i for i in ids if i not in all_tasks]
    if missing:
        raise ValueError(f"未知题目: {missing}；可选({norm}): {sorted(all_tasks)}")
    return [all_tasks[i] for i in ids]


def export_task_bundle(task: EngTask, dest_dir: Path) -> Path:
    """
    S5-T0 导出对外安全题目包：仅含剥离隐藏规则的 ``task.json`` 与无 ``.git`` 的 ``repo/``。

    绝不包含 ``reference/``、``hidden_tests/``、``mutants/`` 或任何未来提交历史。
    """
    bundle = dest_dir / task.id
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True, exist_ok=True)

    raw = json.loads((task.dir / "task.json").read_text(encoding="utf-8"))
    public_meta = {k: v for k, v in raw.items() if k not in _HIDDEN_TASK_FIELDS}
    (bundle / "task.json").write_text(
        json.dumps(public_meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    shutil.copytree(
        task.repo_dir,
        bundle / "repo",
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
    )
    return bundle


def audit_frozen_suites() -> dict[str, Any]:
    """
    S5-T0 冻结题库合规审计：校验许可、提交号、无参考答案混入、无 git 未来历史、以及按仓库去重。

    返回包含 ``ok`` 布尔标志与问题明细 ``issues`` 的字典。
    """
    frozen = load_tasks(suite="frozen")
    holdout = load_tasks(suite="holdout")
    issues: list[str] = []

    frozen_repos: dict[str, list[str]] = {}
    holdout_repos: dict[str, list[str]] = {}

    for group_name, tasks, repo_map in (
        ("frozen", frozen, frozen_repos),
        ("holdout", holdout, holdout_repos),
    ):
        for t in tasks:
            if not t.repo_name:
                issues.append(f"{group_name}/{t.id}: 缺少 repo_name")
            else:
                repo_map.setdefault(t.repo_name, []).append(t.id)
            if not t.license:
                issues.append(f"{group_name}/{t.id}: 缺少 license")
            if not t.pre_fix_commit:
                issues.append(f"{group_name}/{t.id}: 缺少 pre_fix_commit")
            if (t.dir / "reference").exists():
                issues.append(f"{group_name}/{t.id}: 题目包目录内严禁包含 reference/")
            if (t.repo_dir / ".git").exists() or (t.dir / ".git").exists():
                issues.append(f"{group_name}/{t.id}: 题目包内严禁保留 .git 历史")
            if t.reference_patch_dir is None or not t.reference_patch_dir.is_dir():
                issues.append(f"{group_name}/{t.id}: 缺少物理隔离的参考补丁目录")
            if not t.hidden_tests_dir.is_dir():
                issues.append(f"{group_name}/{t.id}: 缺少 hidden_tests/")

    overlap_repos = sorted(set(frozen_repos) & set(holdout_repos))
    if overlap_repos:
        issues.append(f"frozen 与 holdout 存在重叠仓库（违反按仓库去重）: {overlap_repos}")

    return {
        "ok": not issues,
        "frozen_count": len(frozen),
        "holdout_count": len(holdout),
        "frozen_repos": {k: sorted(v) for k, v in sorted(frozen_repos.items())},
        "holdout_repos": {k: sorted(v) for k, v in sorted(holdout_repos.items())},
        "overlap_repos": overlap_repos,
        "issues": issues,
    }
