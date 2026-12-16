"""轻量 token 估算器（CJK 按字计 1 token，其他按 4 字符 1 token）。"""

from __future__ import annotations

import math
import re

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\uf900-\ufaff]")


def count_tokens(text: str) -> int:
    """估算文本 token 数；空串返回 0，非空至少返回 1。"""
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return max(1, math.ceil(cjk + other / 4.0))
