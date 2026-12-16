"""记忆整理（GC）：近似重复合并、高频记忆晋升；严格按分支谱系隔离。"""

from __future__ import annotations

from .search import tokenize


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / (len(a) + len(b) - inter)


def consolidate(store, branch_id=None, threshold: float = 0.72, promote_access: int = 3) -> dict:
    """整理记忆页面：
    - 近似重复的记忆合并（保留重要性最高者，其余归档并建立 absorbed 链接）
    - 被频繁访问（access_count >= promote_access）的记忆提升重要性
    """
    lineage = set(store.lineage_branches(branch_id)) if branch_id else None

    def visible(page: dict) -> bool:
        if lineage is None:
            return True
        origin = page.get("origin_branch")
        return origin is None or origin in lineage

    memories = [p for p in store.list_pages(kind="memory", alive=True) if visible(p)]
    tok_sets = {p["id"]: set(tokenize(p["title"] + " " + p["content"])) for p in memories}
    ordered = sorted(memories, key=lambda p: (-p["importance"], -p["access_count"], p["id"]))

    clusters: list[list[dict]] = []
    for page in ordered:
        placed = False
        for cluster in clusters:
            rep = cluster[0]
            if _jaccard(tok_sets[page["id"]], tok_sets[rep["id"]]) >= threshold:
                cluster.append(page)
                placed = True
                break
        if not placed:
            clusters.append([page])

    merged = []
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        rep = cluster[0]
        others = cluster[1:]
        total_access = sum(int(o["access_count"]) for o in cluster)
        for other in others:
            store.merge_page(other["id"], rep["id"])
        new_importance = min(1.0, round(max(float(p["importance"]) for p in cluster) + 0.05, 2))
        store.set_page_flags(
            rep["id"],
            importance=new_importance,
            meta_extra={"absorbed": [o["id"] for o in others], "absorbed_access": total_access},
        )
        store.log_event(
            "gc_merge",
            branch_id=branch_id,
            kept=rep["id"],
            absorbed=[o["id"] for o in others],
        )
        merged.append({"kept": rep["id"], "absorbed": [o["id"] for o in others]})

    promoted = []
    for page in store.list_pages(kind="memory", alive=True):
        if not visible(page):
            continue
        if int(page["access_count"]) >= promote_access and float(page["importance"]) < 0.9:
            store.set_page_flags(
                page["id"],
                importance=min(1.0, round(float(page["importance"]) + 0.1, 2)),
                meta_extra={"promoted": True},
            )
            promoted.append(page["id"])

    result = {"scanned": len(memories), "merged": merged, "promoted": promoted}
    store.log_event(
        "gc",
        branch_id=branch_id,
        scanned=len(memories),
        merged=len(merged),
        promoted=len(promoted),
    )
    return result
