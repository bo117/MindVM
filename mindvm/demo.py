"""内置离线演示：语料入库 → 从任务检查点分叉 3 条策略分支 → 锦标赛选优 → 记忆整理。"""

from __future__ import annotations

import re
from pathlib import Path

from .config import CORPUS_DIR, DEFAULT_BUDGET, DEFAULT_MAX_STEPS, DEMO_DB, DEMO_TASK
from .kernel import Kernel, branch_stats
from .memory import consolidate
from .planner import ScriptedPlanner
from .store import Store
from .tokens import count_tokens

STRATEGIES = ["breadth", "depth", "risk"]


def split_doc(text: str) -> list[tuple[str, str]]:
    """按一级标题取文档名，按二级标题切成块；没有二级标题时整篇为一块。"""
    lines = text.splitlines()
    title = None
    rest = []
    title_found = False
    for line in lines:
        if not title_found and line.startswith("# "):
            title = line[2:].strip()
            title_found = True
            continue
        rest.append(line)
    sections: list[tuple[str | None, str]] = []
    cur_head = None
    buf: list[str] = []

    def flush():
        nonlocal cur_head, buf
        body = "\n".join(buf).strip()
        if cur_head is not None or body:
            sections.append((cur_head, body))
        cur_head = None
        buf = []

    for line in rest:
        if line.startswith("## "):
            flush()
            cur_head = line[3:].strip()
        else:
            buf.append(line)
    flush()
    if not sections:
        return [(title or "未命名文档", "\n".join(rest).strip())]
    out = []
    for head, body in sections:
        if head and title:
            chunk_title = f"{title} · {head}"
        else:
            chunk_title = head or title or "未命名文档"
        content = f"{head}\n{body}".strip() if head else body
        out.append((chunk_title, content))
    return out


def ingest_corpus(store: Store, corpus_dir=CORPUS_DIR) -> dict:
    """把 data/corpus/*.md 入库为 kind=doc 的全局页面（内容哈希去重，可重复调用）。"""
    files = sorted(Path(corpus_dir).glob("*.md"))
    chunks = created = tokens = 0
    for fp in files:
        text = fp.read_text(encoding="utf-8")
        for title, content in split_doc(text):
            if not content.strip():
                continue
            chunks += 1
            res = store.add_page("doc", title, content, importance=0.55, meta={"source": fp.name})
            if res["created"]:
                created += 1
            tokens += res["tokens"]
    return {"files": len(files), "chunks": chunks, "created": created, "tokens": tokens}


def reset_demo_db(db_path) -> None:
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db_path) + suffix)
        if path.exists():
            path.unlink()


def demo_rubric(answer: str, schemes=("海绵街区", "微电网", "热泵改造")) -> dict:
    """演示任务的 100 分评分量表：覆盖 / 回收期 / 引用 / 结论 / 约束 / 结构。"""
    checks = []
    got = [s for s in schemes if s in answer]
    checks.append(
        {
            "name": "三方案覆盖",
            "weight": 15,
            "earned": round(15 * len(got) / len(schemes), 2),
            "detail": f"{len(got)}/{len(schemes)}",
        }
    )
    paybacks = {"海绵街区": "4.0", "微电网": "3.7", "热泵改造": "5.0"}
    got_pay = [s for s in schemes if paybacks[s] in answer]
    checks.append(
        {
            "name": "回收期计算准确",
            "weight": 25,
            "earned": round(25 * len(got_pay) / len(schemes), 2),
            "detail": f"{len(got_pay)}/{len(schemes)}",
        }
    )
    cites = set(re.findall(r"\[p\d+\]", answer))
    earned = 15 if len(cites) >= 4 else (8 if len(cites) >= 2 else (4 if cites else 0))
    checks.append({"name": "引用来源", "weight": 15, "earned": earned, "detail": f"{len(cites)} 处"})
    rec_ok = bool(re.search(r"(建议|推荐)[^。\n]{0,60}微电网|微电网[^。\n]{0,60}(建议|推荐)", answer))
    checks.append(
        {
            "name": "结论指向微电网",
            "weight": 20,
            "earned": 20 if rec_ok else 0,
            "detail": "符合" if rec_ok else "不符合",
        }
    )
    c_earned, c_detail = 0, []
    for label, pattern in (("15 亿元", r"15\s*亿元"), ("5 年", r"5\s*年"), ("5 万吨", r"5\s*万吨")):
        if re.search(pattern, answer):
            c_earned += 5
            c_detail.append(label)
    checks.append(
        {
            "name": "引用评审约束",
            "weight": 15,
            "earned": c_earned,
            "detail": "、".join(c_detail) or "无",
        }
    )
    headings = re.findall(r"^#{1,3}\s+\S", answer, flags=re.M)
    has_block = "\n- " in answer or "\n|" in answer
    s_earned = (5 if len(headings) >= 2 else 0) + (5 if has_block else 0)
    checks.append(
        {
            "name": "结构清晰",
            "weight": 10,
            "earned": s_earned,
            "detail": f"{len(headings)} 个标题",
        }
    )
    return {"score": round(sum(c["earned"] for c in checks), 2), "checks": checks}


def run_demo(
    db_path=DEMO_DB,
    budget: int = DEFAULT_BUDGET,
    max_steps: int = DEFAULT_MAX_STEPS,
    fresh: bool = True,
    on_step=None,
) -> dict:
    db_path = Path(db_path)
    if fresh:
        reset_demo_db(db_path)
    store = Store(db_path)
    try:
        kernel = Kernel(store, budget=budget, max_steps=max_steps)
        kernel.sync_skills()
        corpus = ingest_corpus(store)
        main = store.ensure_branch("main")
        kernel.ensure_task(main["id"], DEMO_TASK)
        tournament = kernel.run_tournament(
            main["id"],
            DEMO_TASK,
            STRATEGIES,
            planner_factory=lambda strategy: ScriptedPlanner(strategy=strategy),
            rubric_fn=demo_rubric,
            max_steps=max_steps,
            budget=budget,
            adopt=True,
            on_step=on_step,
        )
        active = store.meta_get("active_branch")
        gc = consolidate(store, branch_id=active)
        winner_stats = branch_stats(store, active)
        return {
            "db_path": str(db_path),
            "corpus": corpus,
            "tournament": tournament,
            "gc": gc,
            "winner_stats": winner_stats,
            "winner_branch": active,
            "answer_tokens": count_tokens(tournament["winner"]["answer"]),
        }
    finally:
        store.close()


def ensure_seeded(db_path=DEMO_DB) -> dict | None:
    """确保 Dashboard 用的数据库里有可展示的数据；没有则自动跑一次演示。"""
    path = Path(db_path)
    if not path.exists():
        return run_demo(db_path=path, fresh=True)
    store = Store(path)
    try:
        has_data = bool(store.list_tournaments())
    finally:
        store.close()
    if has_data:
        return None
    return run_demo(db_path=path, fresh=False)
