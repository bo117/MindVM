"""上下文虚拟内存（VMM）：按预算把页面换入常驻集，支持打分、MMR 去冗、缺页换入。"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

from .config import SYSTEM_PROMPT, VmmConfig
from .search import BM25Index, tokenize
from .tokens import count_tokens

GLOBAL_KINDS = ("doc", "skill")
SCOPED_KINDS = ("memory",)


@dataclass
class Entry:
    """常驻上下文中的一条页面记录。"""

    page_id: int
    kind: str
    title: str
    tokens: int
    score: float
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Manifest:
    """一次上下文装配的结果（相当于页表快照）。"""

    branch_id: str
    head_step_id: int | None
    query: str
    budget: int
    system_tokens: int
    entries: list[Entry] = field(default_factory=list)

    @property
    def used_tokens(self) -> int:
        return self.system_tokens + sum(e.tokens for e in self.entries)

    @property
    def free_tokens(self) -> int:
        return max(0, self.budget - self.used_tokens)

    def resident_ids(self) -> list[int]:
        return [e.page_id for e in self.entries]

    def to_dict(self) -> dict:
        return {
            "branch_id": self.branch_id,
            "head_step_id": self.head_step_id,
            "budget": self.budget,
            "system_tokens": self.system_tokens,
            "used_tokens": self.used_tokens,
            "entries": [e.to_dict() for e in self.entries],
        }


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / (len(a) + len(b) - inter)


class ContextVMM:
    """把分支历史 + 全局知识 + 分支可见记忆装配进固定预算的上下文窗口。"""

    def __init__(self, cfg: VmmConfig | None = None):
        self.cfg = cfg or VmmConfig()
        self.system_tokens = count_tokens(SYSTEM_PROMPT)

    # ------------------------------------------------------------ visibility
    def collect_visible_pages(self, store, branch_id, head_step):
        """收集对当前分支可见的页面，并标注每条页面距当前头的步数年龄。"""
        chain = store.ancestors(head_step["id"]) if head_step else []
        chain_len = len(chain)
        lineage = set(store.lineage_branches(branch_id))
        conv_depth: dict[int, int] = {}
        for idx, step in enumerate(chain):
            pid = (step.get("meta") or {}).get("page_id")
            if pid:
                conv_depth[int(pid)] = idx
        pages = []
        for page in store.list_pages(alive=True):
            pid = page["id"]
            kind = page["kind"]
            if pid in conv_depth:
                page["_age"] = (chain_len - 1) - conv_depth[pid]
                pages.append(page)
            elif kind in GLOBAL_KINDS:
                page["_age"] = None
                pages.append(page)
            elif kind in SCOPED_KINDS:
                origin = page.get("origin_branch")
                if origin is None or origin in lineage:
                    page["_age"] = None
                    pages.append(page)
        return pages, chain

    # ------------------------------------------------------------- assemble
    def assemble(
        self,
        store,
        branch_id: str,
        head_step,
        query: str = "",
        budget: int | None = None,
        extra_forced: list[int] | None = None,
    ) -> Manifest:
        budget = int(budget if budget is not None else self.cfg.budget_tokens)
        if budget < self.system_tokens:
            raise ValueError(f"上下文预算 {budget} tokens 小于系统提示所需的 {self.system_tokens} tokens")

        pages, chain = self.collect_visible_pages(store, branch_id, head_step)
        by_id = {p["id"]: p for p in pages}
        index = BM25Index(pages)
        rel_map = index.score_all(query or "")

        task_pid = None
        for step in chain:
            if step["type"] == "task":
                task_pid = (step.get("meta") or {}).get("page_id")
        head_pid = (head_step.get("meta") or {}).get("page_id") if head_step else None

        forced: list[tuple[int, str]] = []
        wanted = [(task_pid, "task")]
        wanted += [(pid, "fault-in") for pid in (extra_forced or [])]
        wanted.append((head_pid, "recent"))
        seen_forced = set()
        for pid, reason in wanted:
            if pid is not None and pid in by_id and pid not in seen_forced:
                forced.append((int(pid), reason))
                seen_forced.add(int(pid))

        used = self.system_tokens
        entries: list[Entry] = []
        chosen: set[int] = set()
        tok_sets: dict[int, set] = {}
        selected_sets: list[set] = []

        def tokset(pid: int) -> set:
            if pid not in tok_sets:
                page = by_id[pid]
                tok_sets[pid] = set(tokenize(page["title"] + " " + page["content"])) or {"∅"}
            return tok_sets[pid]

        for pid, reason in forced:
            page = by_id[pid]
            if used + page["tokens"] <= budget:
                entries.append(
                    Entry(
                        page_id=pid,
                        kind=page["kind"],
                        title=page["title"],
                        tokens=page["tokens"],
                        score=1.0 if reason != "fault-in" else 0.99,
                        reason=reason,
                    )
                )
                used += page["tokens"]
                chosen.add(pid)
                selected_sets.append(tokset(pid))

        # 候选页面打分
        half_life = max(0.5, float(self.cfg.recency_half_life))
        scored: dict[int, tuple[float, float, float]] = {}
        for page in pages:
            pid = page["id"]
            if pid in chosen:
                continue
            rel = rel_map.get(pid, 0.0)
            age = page.get("_age")
            rec = math.exp(-age / half_life) if age is not None else 0.0
            imp = float(page["importance"])
            acc = min(1.0, math.log1p(int(page["access_count"])) / 5.0)
            score = (
                self.cfg.w_relevance * rel
                + self.cfg.w_recency * rec
                + self.cfg.w_importance * imp
                + self.cfg.w_access * acc
            )
            if score > 0.05:
                scored[pid] = (score, rel, rec)

        remaining = sorted(scored.keys(), key=lambda pid: (-scored[pid][0], pid))
        while remaining:
            best_idx = None
            best_val = None
            for idx, pid in enumerate(remaining):
                page = by_id[pid]
                if used + page["tokens"] > budget:
                    continue
                sset = tokset(pid)
                sim = 0.0
                for chosen_set in selected_sets:
                    j = _jaccard(sset, chosen_set)
                    if j > sim:
                        sim = j
                val = scored[pid][0] - self.cfg.diversity_lambda * sim
                if (
                    best_val is None
                    or val > best_val + 1e-12
                    or (abs(val - best_val) <= 1e-12 and pid < remaining[best_idx])
                ):
                    best_val = val
                    best_idx = idx
            if best_idx is None:
                break
            pid = remaining.pop(best_idx)
            page = by_id[pid]
            score, rel, rec = scored[pid]
            kind = page["kind"]
            if kind == "memory":
                reason = "memory"
            elif kind == "skill":
                reason = "skill"
            elif kind == "doc":
                reason = "relevant" if rel >= 0.15 else "prefetch"
            else:
                reason = "recent" if rec >= 0.35 else ("relevant" if rel >= 0.15 else "history")
            entries.append(
                Entry(
                    page_id=pid,
                    kind=kind,
                    title=page["title"],
                    tokens=page["tokens"],
                    score=round(score, 4),
                    reason=reason,
                )
            )
            used += page["tokens"]
            chosen.add(pid)
            selected_sets.append(tokset(pid))

        return Manifest(
            branch_id=branch_id,
            head_step_id=head_step["id"] if head_step else None,
            query=query,
            budget=budget,
            system_tokens=self.system_tokens,
            entries=entries,
        )

    # ------------------------------------------------------------ page fault
    def fault_in(self, store, branch_id, head_step, query, page_id, budget=None, extra_forced=None) -> Manifest:
        """缺页换入：强制把指定页面放进常驻集并重新装配其余部分。"""
        page = store.get_page(page_id)
        if page is None or not page["alive"]:
            raise ValueError(f"页面不存在或已归档: {page_id}")
        forced = [int(page_id)] + list(extra_forced or [])
        return self.assemble(store, branch_id, head_step, query, budget=budget, extra_forced=forced)


def render_context(manifest: Manifest, store) -> str:
    """把 Manifest 渲染成给真实 LLM 看的文本上下文。"""
    parts = [f"[系统]\n{SYSTEM_PROMPT}"]
    for entry in manifest.entries:
        page = store.get_page(entry.page_id)
        if not page:
            continue
        parts.append(
            f"[p{page['id']} · {page['kind']} · {page['title']} · {page['tokens']} tok]\n{page['content']}"
        )
    return "\n\n".join(parts)
