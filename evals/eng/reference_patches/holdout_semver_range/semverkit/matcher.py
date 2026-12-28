from __future__ import annotations

def _parse(v: str) -> tuple[tuple[int, int, int], str]:
    core, pre = (v.split('-', 1) + [''])[:2] if '-' in v else (v, '')
    major, minor, patch = (int(x) for x in core.split('.'))
    return (major, minor, patch), pre

def satisfies(version: str, spec: str) -> bool:
    ver, v_pre = _parse(version.strip())
    s = spec.strip()
    if v_pre and '-' not in s:
        return False
    if s.startswith('^'):
        base, _ = _parse(s[1:])
        if base[0] > 0:
            upper = (base[0] + 1, 0, 0)
        elif base[1] > 0:
            upper = (0, base[1] + 1, 0)
        else:
            upper = (0, 0, base[2] + 1)
        return base <= ver < upper
    if s.startswith('~'):
        base, _ = _parse(s[1:])
        upper = (base[0], base[1] + 1, 0)
        return base <= ver < upper
    base, _ = _parse(s)
    return ver == base
