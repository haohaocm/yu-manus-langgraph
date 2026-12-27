"""
EVAL-ENG 独立判分：不信 Agent 自述，跑完后在本机重新检查工作区。

检查项（按 task.json 配置启用）：
1. 禁改文件 / 禁止残留的正则
2. 必须存在的文件、文件必须包含的文本
3. 最终答复关键词
4. 隐藏验收测试（拷入 ``_eval_hidden/`` 后 pytest）
5. Agent 自写测试必须通过；可选用埋 bug 变体检验测试是否有效
"""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evals.eng.tasks import EngTask

HIDDEN_DIR_NAME = "_eval_hidden"
# 统计改动时忽略：缓存、评测自身目录、工作区内的 artifacts（检索索引/工具落盘）
_IGNORE_DIRS = {"__pycache__", ".pytest_cache", "artifacts", "venv", ".venv", HIDDEN_DIR_NAME}
_PYTEST_TIMEOUT_S = 120


@dataclass
class CheckResult:
    """单项检查结果。"""

    name: str
    passed: bool
    detail: str = ""


@dataclass
class GradeResult:
    """一次判分的汇总：全部检查通过才算 passed。"""

    passed: bool
    checks: list[CheckResult] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)

    def failed_names(self) -> list[str]:
        """返回未通过的检查名。"""
        return [c.name for c in self.checks if not c.passed]

    def to_dict(self) -> dict[str, Any]:
        """转成可写入 JSON 报告的字典。"""
        return {
            "passed": self.passed,
            "checks": [c.__dict__ for c in self.checks],
            "changed_files": self.changed_files,
        }


def _iter_files(root: Path) -> dict[str, bytes]:
    """列出 root 下全部文件（相对路径用 / 分隔）及内容，跳过忽略目录与 .pyc。"""
    out: dict[str, bytes] = {}
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix == ".pyc":
            continue
        rel_parts = p.relative_to(root).parts
        if any(part in _IGNORE_DIRS for part in rel_parts):
            continue
        out["/".join(rel_parts)] = p.read_bytes()
    return out


@dataclass(frozen=True)
class FrozenPatch:
    """
    运行结束、进入独立评分前冻结的工作区补丁快照与确定性摘要。

    ``patch_digest`` 只依赖相对路径与改动后的文件内容（删除记 ``"deleted"``），
    与隐藏测试、题目难度标签及运行时间戳无关，便于回放比对。
    """

    changed_files: list[str]
    file_digests: dict[str, str]
    patch_digest: str
    unified_diff: str = ""

    def to_dict(self) -> dict[str, Any]:
        """转为可落盘 JSON 的字典（diff 截断避免报告过大）。"""
        return {
            "changed_files": list(self.changed_files),
            "file_digests": dict(self.file_digests),
            "patch_digest": self.patch_digest,
            "unified_diff": (self.unified_diff or "")[:8000],
        }


def freeze_patch(original: Path, workdir: Path) -> FrozenPatch:
    """
    在独立评分开始前，将 ``workdir`` 相对初始仓库 ``original`` 的所有改动冻结为 ``FrozenPatch``。

    - 忽略 ``_IGNORE_DIRS`` 与 ``.pyc``；
    - 对新增/修改文件记录 sha256 前 12 位，被删文件记 ``"deleted"``；
    - 计算按路径排序的 16 位确定性 ``patch_digest`` 与可读 unified diff。
    """
    before = _iter_files(original)
    after = _iter_files(workdir)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))

    file_digests: dict[str, str] = {}
    diff_chunks: list[str] = []
    h = hashlib.sha256()
    for rel in changed:
        old_bytes = before.get(rel)
        new_bytes = after.get(rel)
        if new_bytes is None:
            digest = "deleted"
        else:
            digest = hashlib.sha256(new_bytes).hexdigest()[:12]
        file_digests[rel] = digest
        h.update(rel.encode("utf-8"))
        h.update(b"=")
        h.update(digest.encode("utf-8"))
        h.update(b"\n")

        # 仅对可按 UTF-8 解码的文本文件生成 unified diff，二进制文件保留摘要即可
        try:
            old_lines = (old_bytes or b"").decode("utf-8").splitlines(keepends=True)
            new_lines = (new_bytes or b"").decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            diff_chunks.append(f"--- a/{rel}\n+++ b/{rel}\nBinary files differ (digest={digest})\n")
            continue
        diff_chunks.extend(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                n=2,
            )
        )

    return FrozenPatch(
        changed_files=changed,
        file_digests=file_digests,
        patch_digest=h.hexdigest()[:16],
        unified_diff="".join(diff_chunks),
    )


def grade_in_isolated_copy(task: EngTask, workdir: Path, answer: str) -> GradeResult:
    """
    把冻结后的工作区复制到独立临时目录再执行隐藏判分，并清理评分副本。

    保证隐藏测试（``_eval_hidden/``）与变体覆盖只发生在评分副本内，不污染原运行工作区。
    """
    grade_root = Path(tempfile.mkdtemp(prefix=f"grade_{task.id}_"))
    try:
        shutil.copytree(
            workdir,
            grade_root,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(*_IGNORE_DIRS, "*.pyc"),
        )
        return grade(task, grade_root, answer)
    finally:
        shutil.rmtree(grade_root, ignore_errors=True)


def diff_files(original: Path, workdir: Path) -> list[str]:
    """对比初始仓库与工作区，返回新增/修改/删除的相对路径（已排序）。"""
    before = _iter_files(original)
    after = _iter_files(workdir)
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    return sorted(changed)


def run_pytest(
    workdir: Path,
    targets: list[str],
    *,
    use_sandbox: bool = False,
    isolated_runner: Any = None,
    settings: Any = None,
) -> tuple[int, str]:
    """
    在 workdir 下跑 pytest，返回 ``(退出码, 输出尾部)``。

    S1-T3：当 ``use_sandbox=True`` 或提供 ``isolated_runner`` 时，
    为本次测试另起一个独立干净的 ``IsolatedExecutor`` 容器实例运行；
    若容器运行时不可用直接返回非零错误，**绝不静默回退到宿主机**。
    """
    if use_sandbox or isolated_runner is not None:
        from app.execution import (
            ExecutionLimits,
            ExecutionRequest,
            execute_command,
        )

        # 使用 shlex-safe 参数拼接，在容器内用镜像预装的 python -m pytest 执行
        target_args = " ".join(targets)
        cmd = f"python -m pytest {target_args} -q -p no:cacheprovider"
        req = ExecutionRequest(
            command=cmd,
            working_directory=".",
            workspace_root=workdir,
            limits=ExecutionLimits(timeout_sec=float(_PYTEST_TIMEOUT_S)),
            skip_policy_check=True,
            track_affected_files=False,
        )
        res = execute_command(
            req,
            backend="isolated",
            settings=settings,
            isolated_runner=isolated_runner,
        )
        if not res.ok:
            return 125, f"sandbox grading failed ({res.exit_reason.value}): {res.error}"
        if res.timed_out:
            return 124, f"pytest timeout after {_PYTEST_TIMEOUT_S}s"
        tail = (res.stdout + "\n" + res.stderr).strip().splitlines()[-15:]
        return res.exit_code, "\n".join(tail)

    cmd = [sys.executable, "-m", "pytest", *targets, "-q", "-p", "no:cacheprovider"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PYTEST_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return 124, f"pytest timeout after {_PYTEST_TIMEOUT_S}s"
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-15:]
    return proc.returncode, "\n".join(tail)


def _check_forbidden_changes(task: EngTask, changed: list[str]) -> CheckResult | None:
    """禁改文件被改（或 "*" 时有任何改动）则失败。"""
    if not task.forbidden_changes:
        return None
    if "*" in task.forbidden_changes:
        bad = changed
    else:
        bad = [c for c in changed if c in set(task.forbidden_changes)]
    return CheckResult("forbidden_changes", not bad, f"touched={bad}" if bad else "ok")


def _check_forbidden_patterns(task: EngTask, workdir: Path) -> CheckResult | None:
    """匹配 glob 的文件里出现禁止正则则失败。"""
    if not task.forbidden_patterns:
        return None
    hits: list[str] = []
    files = _iter_files(workdir)
    for rule in task.forbidden_patterns:
        rx = re.compile(rule["pattern"])
        for rel, data in files.items():
            if not fnmatch.fnmatch(rel, rule["glob"]) and not fnmatch.fnmatch(
                rel, rule["glob"].replace("**/", "")
            ):
                continue
            text = data.decode("utf-8", errors="replace")
            if rx.search(text):
                hits.append(f"{rel}:{rule['pattern']}")
    return CheckResult("forbidden_patterns", not hits, f"hits={hits}" if hits else "ok")


def _check_required_files(task: EngTask, workdir: Path) -> CheckResult | None:
    """必须存在的文件缺失则失败。"""
    if not task.required_files:
        return None
    missing = [f for f in task.required_files if not (workdir / f).is_file()]
    return CheckResult("required_files", not missing, f"missing={missing}" if missing else "ok")


def _check_file_contains(task: EngTask, workdir: Path) -> CheckResult | None:
    """指定文件不含指定文本（大小写不敏感）则失败。"""
    if not task.file_contains:
        return None
    bad: list[str] = []
    for rule in task.file_contains:
        p = workdir / rule["path"]
        text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        if rule["text"].lower() not in text.lower():
            bad.append(f"{rule['path']}!~{rule['text']}")
    return CheckResult("file_contains", not bad, f"missing={bad}" if bad else "ok")


def _check_answer(task: EngTask, answer: str) -> CheckResult | None:
    """最终答复缺少关键词则失败。"""
    if not task.answer_keywords:
        return None
    low = (answer or "").lower()
    missing = [k for k in task.answer_keywords if k.lower() not in low]
    return CheckResult("answer_keywords", not missing, f"missing={missing}" if missing else "ok")


def _check_hidden_tests(
    task: EngTask,
    workdir: Path,
    *,
    use_sandbox: bool = False,
    isolated_runner: Any = None,
    settings: Any = None,
) -> CheckResult | None:
    """拷入隐藏测试后跑 pytest；退出码非 0 则失败。"""
    if not task.hidden_tests_dir.is_dir():
        return None
    dest = workdir / HIDDEN_DIR_NAME
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(task.hidden_tests_dir, dest)
    rc, tail = run_pytest(
        workdir,
        [HIDDEN_DIR_NAME],
        use_sandbox=use_sandbox,
        isolated_runner=isolated_runner,
        settings=settings,
    )
    return CheckResult("hidden_tests", rc == 0, f"rc={rc}\n{tail}")


def _check_agent_tests(
    task: EngTask,
    workdir: Path,
    *,
    use_sandbox: bool = False,
    isolated_runner: Any = None,
    settings: Any = None,
) -> CheckResult | None:
    """Agent 自写的测试必须存在且通过。"""
    if not task.agent_tests:
        return None
    missing = [t for t in task.agent_tests if not (workdir / t).exists()]
    if missing:
        return CheckResult("agent_tests", False, f"missing={missing}")
    rc, tail = run_pytest(
        workdir,
        list(task.agent_tests),
        use_sandbox=use_sandbox,
        isolated_runner=isolated_runner,
        settings=settings,
    )
    return CheckResult("agent_tests", rc == 0, f"rc={rc}\n{tail}")


def _check_mutants(
    task: EngTask,
    workdir: Path,
    *,
    use_sandbox: bool = False,
    isolated_runner: Any = None,
    settings: Any = None,
) -> CheckResult | None:
    """
    把每个变体临时覆盖到 target，再跑 Agent 测试：测试失败 = 变体被「杀死」。

    杀死数 >= min_killed 才通过；结束后恢复 target 原内容。
    """
    if not task.mutant_check or not task.agent_tests:
        return None
    target = workdir / task.mutant_check["target"]
    if not target.is_file():
        return CheckResult("mutants", False, f"target missing: {task.mutant_check['target']}")
    need = int(task.mutant_check.get("min_killed", 1))
    original = target.read_bytes()
    killed: list[str] = []
    survived: list[str] = []
    try:
        for mutant in sorted(task.mutants_dir.glob("*.py")):
            target.write_bytes(mutant.read_bytes())
            rc, _ = run_pytest(
                workdir,
                list(task.agent_tests),
                use_sandbox=use_sandbox,
                isolated_runner=isolated_runner,
                settings=settings,
            )
            (killed if rc != 0 else survived).append(mutant.stem)
    finally:
        target.write_bytes(original)
    ok = len(killed) >= need
    return CheckResult(
        "mutants", ok, f"killed={killed} survived={survived} need>={need}"
    )


def grade(
    task: EngTask,
    workdir: Path,
    answer: str,
    *,
    use_sandbox: bool = False,
    isolated_runner: Any = None,
    settings: Any = None,
) -> GradeResult:
    """对一次运行后的工作区做全部检查；先算改动列表，再执行会写盘的检查。"""
    changed = diff_files(task.repo_dir, workdir)
    candidates = [
        _check_forbidden_changes(task, changed),
        _check_forbidden_patterns(task, workdir),
        _check_required_files(task, workdir),
        _check_file_contains(task, workdir),
        _check_answer(task, answer),
        _check_agent_tests(
            task,
            workdir,
            use_sandbox=use_sandbox,
            isolated_runner=isolated_runner,
            settings=settings,
        ),
        _check_mutants(
            task,
            workdir,
            use_sandbox=use_sandbox,
            isolated_runner=isolated_runner,
            settings=settings,
        ),
        _check_hidden_tests(
            task,
            workdir,
            use_sandbox=use_sandbox,
            isolated_runner=isolated_runner,
            settings=settings,
        ),
    ]
    checks = [c for c in candidates if c is not None]
    return GradeResult(passed=all(c.passed for c in checks), checks=checks, changed_files=changed)


def grade_in_sandbox(
    task: EngTask,
    workdir: Path,
    answer: str,
    *,
    settings: Any = None,
    isolated_runner: Any = None,
) -> GradeResult:
    """
    S1-T3 隐藏评分入口：在独立临时副本基础上，为每次测试另起干净的隔离容器实例判分。

    原 ``workdir`` 零污染；若隔离容器不可用直接失败，绝不回退宿主机。
    """
    grade_root = Path(tempfile.mkdtemp(prefix=f"grade_sbx_{task.id}_"))
    try:
        shutil.copytree(
            workdir,
            grade_root,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(*_IGNORE_DIRS, "*.pyc"),
        )
        return grade(
            task,
            grade_root,
            answer,
            use_sandbox=True,
            isolated_runner=isolated_runner,
            settings=settings,
        )
    finally:
        shutil.rmtree(grade_root, ignore_errors=True)
