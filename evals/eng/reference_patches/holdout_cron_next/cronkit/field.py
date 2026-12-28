from __future__ import annotations

def expand_field(expr: str, min_val: int, max_val: int) -> list[int]:
    result: set[int] = set()
    for part in expr.split(','):
        part = part.strip()
        if not part:
            raise ValueError('empty cron part')
        step = 1
        if '/' in part:
            base, step_s = part.split('/', 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError('step must be > 0')
        else:
            base = part
        if base == '*':
            start, end = min_val, max_val
        elif '-' in base:
            a, b = base.split('-', 1)
            start, end = int(a), int(b)
            if start > end or start < min_val or end > max_val:
                raise ValueError('range out of bounds')
        else:
            val = int(base)
            if val < min_val or val > max_val:
                raise ValueError('value out of bounds')
            start, end = val, val
        result.update(range(start, end + 1, step))
    return sorted(result)
