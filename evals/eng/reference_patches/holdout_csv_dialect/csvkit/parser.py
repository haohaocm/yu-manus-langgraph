from __future__ import annotations

def parse_csv_line(line: str) -> list[str]:
    fields: list[str] = []
    buf: list[str] = []
    in_quotes = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quotes:
            if ch == '"':
                if i + 1 < n and line[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                in_quotes = False
            else:
                buf.append(ch)
        else:
            if ch == '"':
                in_quotes = True
            elif ch == ',':
                fields.append(''.join(buf))
                buf.clear()
            else:
                buf.append(ch)
        i += 1
    if in_quotes:
        raise ValueError('unclosed quote')
    fields.append(''.join(buf))
    return fields
