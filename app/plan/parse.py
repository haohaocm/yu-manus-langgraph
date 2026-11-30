"""从模型输出解析计划步骤列表。"""

from __future__ import annotations

import json
import re


def parse_plan_output(raw: str) -> list[str]:
    """
    从模型输出解析步骤列表。

    支持：JSON ``{\"steps\":[...]}`` / 编号列表 / 行首 ``- `` 或 ``* ``。
    最多返回 12 步；解析失败或空输入返回空列表。
    """
    text = (raw or "").strip()
    if not text:
        return []

    json_match = re.search(r"\{[\s\S]*\}", text)
    if json_match:
        try:
            data = json.loads(json_match.group(0))
            if isinstance(data, dict):
                steps = data.get("steps")
                if isinstance(steps, list):
                    out = [str(s).strip() for s in steps if str(s).strip()]
                    if out:
                        return out[:12]
        except json.JSONDecodeError:
            pass

    steps: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(?:\d+[\.\)、]|\-|\*)\s*(.+)$", line)
        if m:
            steps.append(m.group(1).strip())
    return steps[:12]
