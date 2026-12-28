"""CA-1：工作区内安全写文本。

- S1 纯函数：``write_text_safe``（整文件覆盖）、``str_replace_safe``（局部替换）
- S2 Agent 工具：``write_file`` / ``str_replace``（薄包装，走 Settings 默认备份/上限）
- 路径一律经 ``resolve_safe``；超大 / 含 NUL 拒绝
- ``.py`` 写前守卫：语法不合法拒写；``write_file`` 覆盖删掉原有顶层 def/class 拒写
"""

from __future__ import annotations

import ast
import difflib
import re
import threading
from pathlib import Path

from langchain_core.tools import tool

from app.config import Settings, get_settings
from app.search.incremental import mark_dirty, normalize_index_path
from app.tools.file_fingerprint import fingerprint_bytes
from app.tools.path_lock import locked_write
from app.tools.path_sandbox import PathSandboxError, get_workspace_root, resolve_safe

# S5-T3 RBE-RELAX：记录守卫预检放行时的文件指纹，供 str_replace_safe 在写锁内二次复核防并发改写
_RBE_EXPECTED_SHA_LOCK = threading.Lock()
_RBE_EXPECTED_SHA: dict[Path, str] = {}


def register_rbe_expected_sha(target: Path, sha: str) -> None:
    """登记 RBE-RELAX 放行前加锁测得的文件指纹，供紧随其后的 ``str_replace_safe`` 锁内复核。"""
    with _RBE_EXPECTED_SHA_LOCK:
        _RBE_EXPECTED_SHA[target.resolve()] = sha


def _pop_rbe_expected_sha(target: Path) -> str | None:
    """取出并消费该路径对应的 RBE-RELAX 预检指纹（一次性生效）。"""
    with _RBE_EXPECTED_SHA_LOCK:
        return _RBE_EXPECTED_SHA.pop(target.resolve(), None)


def _maybe_mark_search_dirty(
    path: str,
    target: Path,
    *,
    root: Path | None,
    settings: Settings | None,
) -> None:
    """写盘成功后登记检索脏路径（``SEARCH_INCREMENTAL`` 开启时）。"""
    s = settings or get_settings()
    if not bool(getattr(s, "search_incremental", True)):
        return
    base = (root if root is not None else get_workspace_root(s)).resolve()
    try:
        rel = target.resolve().relative_to(base).as_posix()
    except ValueError:
        rel = normalize_index_path(path)
    if rel:
        mark_dirty(rel)

_BAK_SUFFIX = ".ca1.bak"


def _max_write_bytes(settings: Settings | None, override: int | None) -> int:
    if override is not None:
        return max(1, int(override))
    s = settings or get_settings()
    return max(1, int(getattr(s, "max_write_bytes", 512_000) or 512_000))


def _backup_enabled(settings: Settings | None, override: bool | None) -> bool:
    if override is not None:
        return bool(override)
    s = settings or get_settings()
    return bool(getattr(s, "write_backup", True))


def _reject_content(content: str, *, max_bytes: int) -> str | None:
    """校验待写入字符串；不合格返回 error 文案，合格返回 None。"""
    if content is None:  # type: ignore[comparison-overlap]
        return "error: content is None"
    if not isinstance(content, str):
        return "error: content must be str"
    if "\x00" in content:
        return "error: refuses binary-like content (NUL byte)"
    try:
        raw = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        return f"error: content is not UTF-8 encodable: {exc}"
    if len(raw) > max_bytes:
        return f"error: content exceeds max_write_bytes={max_bytes} (got {len(raw)} bytes)"
    return None


def _flag(settings: Settings | None, name: str, default: bool = True) -> bool:
    """读取布尔开关（未显式传 settings 时用全局配置）。"""
    s = settings or get_settings()
    return bool(getattr(s, name, default))


def _python_syntax_error(path: str, text: str) -> str | None:
    """
    对 Python 源码做 ``ast.parse``；合法返回 None，否则返回 error 文案（含行号、出错行）。

    出错行里有字面量 ``\\n`` 时追加提示：多半是 JSON 参数多转义了一层。
    """
    try:
        ast.parse(text)
        return None
    except SyntaxError as exc:
        lines = text.splitlines()
        lineno = exc.lineno or 0
        bad = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
        msg = (
            f"error: python syntax error in {path} line {lineno}: {exc.msg}; "
            f"offending line: {bad[:200]!r}; file left unchanged"
        )
        if "\\n" in bad:
            msg += (
                "; hint: the line contains a literal backslash-n — the JSON argument was "
                "probably double-escaped; use a single \\n escape for newlines"
            )
        return msg


def _top_level_defs(text: str) -> set[str] | None:
    """返回模块顶层函数/类名；源码本身不合法时返回 None（不做比较）。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def _python_write_guard(
    path: str,
    target: Path,
    new_text: str,
    old_text: str | None,
    *,
    settings: Settings | None,
    check_removed_defs: bool,
    allow_if_old_broken: bool,
) -> str | None:
    """
    ``.py`` 写入前守卫；通过返回 None，否则返回 error 文案（调用方据此拒写）。

    - 语法检查：新内容不合法则拒写；``allow_if_old_broken`` 时若原文件本来就不合法则放行
      （``str_replace`` 分步修复一个坏文件时，中间状态可能仍不合法）
    - 删定义检查（``check_removed_defs``，用于 ``write_file`` 覆盖）：原有顶层 def/class 消失则拒写
    """
    if target.suffix != ".py":
        return None
    if _flag(settings, "write_py_syntax_check"):
        err = _python_syntax_error(path, new_text)
        old_broken = old_text is not None and _top_level_defs(old_text) is None
        if err and not (allow_if_old_broken and old_broken):
            return err
    if check_removed_defs and old_text is not None and _flag(settings, "write_guard_removed_defs"):
        old_defs = _top_level_defs(old_text)
        new_defs = _top_level_defs(new_text)
        if old_defs is not None and new_defs is not None:
            removed = sorted(old_defs - new_defs)
            if removed:
                return (
                    f"error: write_file would remove existing definitions {removed} from {path}; "
                    "write_file replaces the whole file. To add or change code use str_replace, "
                    "or include those definitions in content; file left unchanged"
                )
    return None


def _closest_line(old: str, text: str) -> tuple[int, str] | None:
    """
    在全文中找与 ``old`` 首个非空行最接近的一行。

    返回 ``(行号, 原文行)``；没有非空目标行、文件为空或相似度过低时返回 None。
    比较时忽略首尾空白，但返回的仍是文件里的原始行，方便模型逐字复制缩进。
    """
    target = next((line.strip() for line in old.splitlines() if line.strip()), "")
    if not target:
        return None
    best: tuple[float, int, str] | None = None
    for lineno, line in enumerate(text.splitlines(), start=1):
        candidate = line.strip()
        if not candidate:
            continue
        ratio = difflib.SequenceMatcher(None, target, candidate).ratio()
        if best is None or ratio > best[0]:
            best = (ratio, lineno, line)
    if best is None or best[0] < 0.45:
        return None
    return best[1], best[2]


DIFF_HINT_MARKER = "; mismatch:"
_SHORTEN_TIP = (
    "; tip: copy a shorter old (3-5 unique lines right around the change) "
    "verbatim from the latest read_file output"
)
_SKIP_LOOKAHEAD = 3
_MAX_ANCHORS = 50


def _clip(line: str) -> str:
    """报错里引用一行原文：截 200 字符并 repr，保留缩进与引号便于模型逐字复制。"""
    return repr(line[:200])


def _find_anchors(first: str, file_lines: list[str]) -> list[int]:
    """
    找 ``old`` 首个非空行在文件中可能对应的行（0 基下标，最多 ``_MAX_ANCHORS`` 个）。

    命中条件：去首尾空白后完全相等，或文件行以它结尾（``old`` 从一行中间开始抄）。
    """
    target = first.strip()
    hits: list[int] = []
    for idx, line in enumerate(file_lines):
        if line.strip() == target or line.endswith(first):
            hits.append(idx)
            if len(hits) >= _MAX_ANCHORS:
                break
    return hits


def _walk_from(
    old_lines: list[str], file_lines: list[str], i: int, j: int
) -> tuple[int, str | None]:
    """
    从 ``old`` 第 i 行、文件第 j 行（均 0 基）起逐行比对，找第一处断点。

    返回 ``(连续对上的行数, 断点描述)``；全部对上时描述为 None。
    首行允许是文件行的后缀、末行允许是文件行的前缀（``str_replace`` 是子串匹配）。
    断点按「空白不同 → 漏抄文件行 → old 多一行 → 超出文件末尾 → 内容不同」的顺序判定。
    """
    first_i, last_i = i, len(old_lines) - 1
    matched = 0
    while i < len(old_lines):
        o = old_lines[i]
        if j >= len(file_lines):
            return matched, (
                f"old line {i + 1} and after run past the end of the file "
                f"(file has {len(file_lines)} lines)"
            )
        f = file_lines[j]
        same = (
            o == f
            or (i == first_i and o.strip() != "" and f.endswith(o))
            or (i == last_i and f.startswith(o))
        )
        if same:
            matched += 1
            i += 1
            j += 1
            continue
        if o.strip() == f.strip():
            return matched, (
                f"old line {i + 1} has different indentation/whitespace "
                f"from file line {j + 1}: {_clip(f)}"
            )
        if o.strip():
            for k in range(1, _SKIP_LOOKAHEAD + 1):
                if j + k < len(file_lines) and file_lines[j + k].strip() == o.strip():
                    skipped = file_lines[j : j + k]
                    where = f"line {j + 1}" if k == 1 else f"lines {j + 1}-{j + k}"
                    quoted = " | ".join(_clip(s) for s in skipped)
                    return matched, (
                        f"old line {i + 1} skips file {where} (missing from old): {quoted}"
                    )
        if i + 1 < len(old_lines) and f.strip() and old_lines[i + 1].strip() == f.strip():
            return matched, (
                f"old line {i + 1} is not in the file: {_clip(o)} "
                f"(file line {j + 1} is {_clip(f)})"
            )
        return matched, (
            f"old line {i + 1} differs from file line {j + 1}: "
            f"old {_clip(o)} vs file {_clip(f)}"
        )
    return matched, None


def _diff_hint(old: str, text: str) -> str | None:
    """
    STR-REPLACE-DIFF-HINT：``old`` 整体找不到时，指出它从哪一行开始与文件对不上。

    用 ``old`` 首个非空行在文件里定位锚点（多处时取连续对上最多的），再逐行比对；
    返回以 ``DIFF_HINT_MARKER`` 开头的报错片段；首行在文件里找不到时返回 None（调用方退回 closest line）。
    """
    old_lines = old.splitlines()
    file_lines = text.splitlines()
    start = next((k for k, line in enumerate(old_lines) if line.strip()), None)
    if start is None:
        return None
    anchors = _find_anchors(old_lines[start], file_lines)
    if not anchors:
        return None
    best: tuple[int, int, str | None] | None = None
    for a in anchors:
        matched, desc = _walk_from(old_lines, file_lines, start, a)
        if best is None or matched > best[0]:
            best = (matched, a, desc)
    matched, anchor, desc = best
    if desc is None:
        eol = " (the file uses CRLF line endings)" if "\r\n" in text else ""
        desc = (
            f"every line of old matches file lines {anchor + 1}-{anchor + matched}, "
            f"but not as one block; check trailing whitespace and line endings{eol}"
        )
    return f"{DIFF_HINT_MARKER} old starts at file line {anchor + 1}; {desc}"


_ESCAPE_SEQ_RE = re.compile(r'\\(n|t|r|"|\\)')
_ESCAPE_MAP = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
_DOUBLE_ESCAPE_HINT = (
    "; hint: old contains a literal backslash-n but no real newline — the JSON argument "
    "was probably double-escaped; use a single \\n escape for newlines"
)


def _looks_double_escaped(s: str) -> bool:
    """疑似 JSON 多转义了一层：没有真换行，却含字面量反斜杠 + n。"""
    return "\n" not in s and "\\n" in s


def _unescape_once(s: str) -> str:
    """按 JSON 规则把 ``\\n`` ``\\t`` ``\\r`` ``\\"`` ``\\\\`` 还原一层；其它反斜杠原样保留。"""
    return _ESCAPE_SEQ_RE.sub(lambda m: _ESCAPE_MAP[m.group(1)], s)


def _backup_path(target: Path) -> Path:
    return target.with_name(target.name + _BAK_SUFFIX)


def _maybe_backup(target: Path, *, enabled: bool) -> str:
    """若目标已存在且开启备份，写成 ``name.ca1.bak``；返回 backup= 字段值。"""
    if not enabled or not target.is_file():
        return "none"
    bak = _backup_path(target)
    try:
        bak.write_bytes(target.read_bytes())
    except OSError as exc:
        raise OSError(f"backup failed: {exc}") from exc
    return bak.name


def write_text_safe(
    path: str,
    content: str,
    *,
    root: Path | None = None,
    settings: Settings | None = None,
    backup: bool | None = None,
    max_write_bytes: int | None = None,
) -> str:
    """
    整文件写入：新建或覆盖。不接收「旧内容」——要局部替换请用 ``str_replace_safe``。

    返回 ``ok ...`` 或 ``error: ...``（与读工具风格一致）；成功时带 ``sha=``（写入后内容指纹，供 RBE-STALE 比对）。
    """
    limit = _max_write_bytes(settings, max_write_bytes)
    bad = _reject_content(content, max_bytes=limit)
    if bad:
        return bad

    try:
        target = resolve_safe(path, root=root, settings=settings)
    except PathSandboxError as exc:
        return f"error: {exc}"

    with locked_write([target], settings=settings):
        if target.exists() and target.is_dir():
            return f"error: path is a directory: {path}"

        old_text: str | None = None
        if target.is_file():
            try:
                old_text = target.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                old_text = None
        guard = _python_write_guard(
            path,
            target,
            content,
            old_text,
            settings=settings,
            check_removed_defs=True,
            allow_if_old_broken=False,
        )
        if guard:
            return guard

        do_bak = _backup_enabled(settings, backup)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            bak_name = _maybe_backup(target, enabled=do_bak)
            raw = content.encode("utf-8")
            target.write_bytes(raw)
        except OSError as exc:
            return f"error: cannot write {path}: {exc}"

        _maybe_mark_search_dirty(path, target, root=root, settings=settings)
        return f"ok path={path} bytes={len(raw)} backup={bak_name} sha={fingerprint_bytes(raw)}"


def str_replace_safe(
    path: str,
    old: str,
    new: str,
    *,
    replace_all: bool = False,
    root: Path | None = None,
    settings: Settings | None = None,
    backup: bool | None = None,
    max_write_bytes: int | None = None,
    expected_sha: str | None = None,
) -> str:
    """
    在已有文本文件中把 ``old`` 换成 ``new``。

    - ``replace_all=False``（默认）：``old`` 必须恰好出现一次，否则报错
    - ``replace_all=True``：替换全部出现；一次都没有则报错
    - LOCAL-ESCAPE：``old`` 一次都找不到且疑似双重转义（无真换行、含字面 ``\\n``）时，
      开关 ``str_replace_unescape_enabled`` 开则把 ``old``（及同样疑似的 ``new``）还原一层再匹配，
      成功结果带 ``unescaped=true``；仍找不到或开关关时，报错追加双重转义提示
    - STR-REPLACE-DIFF-HINT：找不到时（开关 ``str_replace_diff_hint_enabled``）逐行比对给出断点
      （``; mismatch: ...`` + 缩短 old 建议）；首行在文件里都找不到时退回 ``closest line`` 提示
    - 成功结果带 ``sha=``：替换后整文件内容指纹（RBE-STALE 守卫据此判断之后是否被外部改过）
    """
    if not isinstance(old, str) or not isinstance(new, str):
        return "error: old and new must be str"
    if old == "":
        return "error: old must be non-empty"
    if "\x00" in old or "\x00" in new:
        return "error: refuses binary-like content (NUL byte)"

    try:
        target = resolve_safe(path, root=root, settings=settings)
    except PathSandboxError as exc:
        return f"error: {exc}"

    with locked_write([target], settings=settings):
        if not target.exists():
            return f"error: path does not exist: {path}"
        if not target.is_file():
            return f"error: not a file: {path}"

        try:
            raw = target.read_bytes()
        except OSError as exc:
            return f"error: cannot read {path}: {exc}"

        # S5-T3 RBE-RELAX：修改前在写锁内复核预期指纹，防止预检与落盘之间发生并发改写（TOCTOU）
        check_sha = expected_sha if expected_sha is not None else _pop_rbe_expected_sha(target)
        if check_sha and fingerprint_bytes(raw) != check_sha:
            return (
                f"error: read_before_edit: concurrent modification detected for {path}; "
                "call read_file on it first, then retry the edit."
            )

        if b"\x00" in raw[:8000]:
            return f"error: refuses binary file: {path}"

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"error: file is not valid UTF-8: {path}"

        count = text.count(old)
        unescaped = False
        if count == 0:
            suspicious = _looks_double_escaped(old)
            if suspicious and _flag(settings, "str_replace_unescape_enabled"):
                fixed_old = _unescape_once(old)
                fixed_count = text.count(fixed_old)
                if fixed_count > 0:
                    old, count, unescaped = fixed_old, fixed_count, True
                    if _looks_double_escaped(new):
                        new = _unescape_once(new)
        if count == 0:
            msg = (
                f"error: old text not found in {path}; "
                "call read_file first and copy old verbatim from its output, "
                "including indentation and line breaks"
            )
            hint = None
            if _flag(settings, "str_replace_diff_hint_enabled"):
                hint = _diff_hint(_unescape_once(old) if suspicious else old, text)
            if hint:
                msg += hint + _SHORTEN_TIP
            else:
                closest = _closest_line(old, text)
                if closest is not None:
                    lineno, line = closest
                    msg += f"; closest line {lineno}: {line[:200]!r}"
            if suspicious:
                msg += _DOUBLE_ESCAPE_HINT
            return msg
        if not replace_all and count > 1:
            note = " (after undoing double-escaped \\n in old)" if unescaped else ""
            return (
                f"error: old text found {count} times in {path}{note}; "
                "pass replace_all=true to replace all, or make old unique"
            )

        updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        limit = _max_write_bytes(settings, max_write_bytes)
        bad = _reject_content(updated, max_bytes=limit)
        if bad:
            return bad
        guard = _python_write_guard(
            path,
            target,
            updated,
            text,
            settings=settings,
            check_removed_defs=False,
            allow_if_old_broken=True,
        )
        if guard:
            return guard

        do_bak = _backup_enabled(settings, backup)
        try:
            bak_name = _maybe_backup(target, enabled=do_bak)
            out = updated.encode("utf-8")
            target.write_bytes(out)
        except OSError as exc:
            return f"error: cannot write {path}: {exc}"

        _maybe_mark_search_dirty(path, target, root=root, settings=settings)
        return (
            f"ok path={path} bytes={len(out)} "
            f"replacements={count if replace_all else 1} "
            f"backup={bak_name} sha={fingerprint_bytes(out)}"
            + (" unescaped=true" if unescaped else "")
        )


@tool
def write_file(path: str, content: str) -> str:
    """Create a new UTF-8 text file, or REPLACE an existing file entirely (full-file write).

    WARNING: the whole file becomes exactly `content`; anything not included in `content`
    is deleted. To add a function or change part of an existing file, use `str_replace`
    instead. To overwrite an EXISTING file you must first `read_file` it in an EARLIER step
    of this task (a read in the same tool-call batch does not count; a file you wrote yourself
    earlier in this task is fine); otherwise the write is rejected with `error: read_before_edit`
    and the file is unchanged. If the file changed after your last read/write (e.g. via `run_shell`),
    `read_file` it again first. New files need no read.
    For `.py` files the write is rejected (file unchanged) if `content` is not valid Python
    or drops existing top-level functions/classes.

    Args:
        path: Relative path from workspace root.
        content: Full new file contents (UTF-8 text; no NUL bytes). Use real newlines
            (a single `\\n` escape in JSON), never a double-escaped `\\\\n`.
    """
    return write_text_safe(path, content)


@tool
def str_replace(path: str, old: str, new: str, replace_all: bool = False) -> str:
    """Replace text in an existing UTF-8 file inside the workspace root (partial edit).

    Preferred way to modify or extend an existing file: to add a function, anchor `old`
    on an existing line and put that line plus the new code in `new`.
    You must `read_file` the target in an EARLIER step of this task before editing it (a read in
    the same tool-call batch does not count; a file you wrote yourself earlier in this task is
    fine); otherwise the edit is rejected with
    `error: read_before_edit` and the file is unchanged. If the file changed after your last
    read/write (e.g. via `run_shell`), `read_file` it again first.
    For `.py` files the edit is rejected (file unchanged) if it would make the file invalid Python.

    Args:
        path: Relative path from workspace root.
        old: Exact substring to find (must be non-empty), copied verbatim from `read_file`
            output including indentation and line breaks.
        new: Replacement substring.
        replace_all: If false (default), old must occur exactly once; if true, replace all.
    """
    return str_replace_safe(path, old, new, replace_all=replace_all)
