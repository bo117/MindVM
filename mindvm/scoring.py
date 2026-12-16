"""通用评分量表（供非演示任务与 Dashboard 锦标赛按钮使用）。"""

from __future__ import annotations

import re

from .tokens import count_tokens


def generic_rubric(answer: str, **kwargs) -> dict:
    """结构 / 引用 / 篇幅 / 结论 四项通用评分，总分 100。"""
    checks = []

    headings = re.findall(r"^#{1,3}\s+\S", answer, flags=re.M)
    has_block = ("\n- " in answer or "\n|" in answer)
    checks.append(
        {
            "name": "结构完整（标题 + 列表/表格）",
            "weight": 30,
            "earned": (15 if headings else 0) + (15 if has_block else 0),
            "detail": f"{len(headings)} 个标题",
        }
    )

    cites = set(re.findall(r"\[p\d+\]", answer))
    earned = 25 if len(cites) >= 2 else (12 if len(cites) == 1 else 0)
    checks.append({"name": "引用来源", "weight": 25, "earned": earned, "detail": f"{len(cites)} 处"})

    toks = count_tokens(answer)
    earned = 25 if 60 <= toks <= 1500 else (10 if toks > 0 else 0)
    checks.append({"name": "篇幅适中（60–1500 tokens）", "weight": 25, "earned": earned, "detail": f"{toks} tok"})

    has_conclusion = bool(re.search(r"(结论|建议|总结|推荐)", answer))
    checks.append({"name": "给出结论", "weight": 20, "earned": 20 if has_conclusion else 0})

    total = round(sum(c["earned"] for c in checks), 2)
    return {"score": total, "checks": checks}
