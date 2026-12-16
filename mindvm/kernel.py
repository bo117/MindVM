"""Agent 内核：步骤循环、工具执行、缺页记账、分叉/回退、锦标赛（Beam Search 式选优）。"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

from .config import DEFAULT_BUDGET, DEFAULT_MAX_STEPS, SKILLS_DIR, VmmConfig
from .search import BM25Index
from .skills import SkillRegistry, sync_skill_pages
from .store import Store
from .vmm import ContextVMM, Manifest, render_context

TOOL_DOCS = {
    "ctx.search": "检索语料/技能/记忆页面，返回命中的页面编号、标题与摘要（不会把全文塞进上下文）",
    "ctx.open": "打开指定页面；若不在常驻上下文则触发缺页换入（page fault）",
    "ctx.remember": "把关键事实写入长期记忆（按分支谱系隔离）",
    "ctx.recall": "在长期记忆中检索",
    "skill.list": "列出可用技能",
    "skill.read": "读取技能说明（SKILL.md），把程序性记忆换入上下文",
    "skill.invoke": "执行技能（子进程隔离）",
}


@dataclass
class ToolOutcome:
    text: str
    data: dict = field(default_factory=dict)
    ref_page_id: int | None = None


@dataclass
class AgentContext:
    task: str
    branch_id: str
    step_index: int
    manifest: Manifest
    resident_ids: list[int]
    last_result: dict | None
    history: list[dict]
    budget: int
    rendered_context: str
    tools: dict


class Kernel:
    """MindVM 内核：把 VMM、技能、工具与分支调度组合起来。"""

    def __init__(self, store: Store, budget: int | None = None, max_steps: int | None = None, skills=None):
        self.store = store
        self.budget = int(budget or DEFAULT_BUDGET)
        self.max_steps = int(max_steps or DEFAULT_MAX_STEPS)
        self.vmm = ContextVMM(VmmConfig(budget_tokens=self.budget))
        self.skills = skills or SkillRegistry(SKILLS_DIR)
        self.skill_page_ids: dict[str, int] = {}
        self.skills_synced = False

    # ----------------------------------------------------------------- skills
    def sync_skills(self) -> dict[str, int]:
        self.skill_page_ids = sync_skill_pages(self.store, self.skills)
        self.skills_synced = True
        return self.skill_page_ids

    # ----------------------------------------------------------------- search
    def search(self, query: str, k: int = 5, branch_id=None, kinds=None) -> list[dict]:
        q = (query or "").strip()
        if not q:
            return []
        lineage = set(self.store.lineage_branches(branch_id)) if branch_id else None
        pages = []
        for page in self.store.list_pages(alive=True):
            kind = page["kind"]
            if kinds is not None:
                if kind not in kinds:
                    continue
            elif kind not in ("doc", "skill", "memory"):
                continue
            if kind == "memory" and lineage is not None:
                origin = page.get("origin_branch")
                if origin is not None and origin not in lineage:
                    continue
            pages.append(page)
        index = BM25Index(pages)
        hits = index.search(q, k=max(1, min(int(k), 20)))
        by_id = {p["id"]: p for p in pages}
        out = []
        for hit in hits:
            page = by_id[hit["id"]]
            snippet = re.sub(r"\s+", " ", page["content"]).strip()
            if len(snippet) > 90:
                snippet = snippet[:90] + "…"
            out.append(
                {
                    "id": page["id"],
                    "title": page["title"],
                    "kind": page["kind"],
                    "score": round(hit["score"], 3),
                    "tokens": page["tokens"],
                    "snippet": snippet,
                }
            )
        return out

    # ------------------------------------------------------------------ tasks
    def ensure_task(self, branch_id: str, task: str) -> dict:
        head = self.store.head_step(branch_id)
        if head is not None and head["type"] == "task" and head["content"] == task:
            return head
        with self.store.transaction():
            page = self.store.add_page("task", "任务", task, importance=0.95, origin_branch=branch_id)
            meta = {"page_id": page["id"], "resident": [], "loaded": [page["id"]], "evicted": [], "faults": []}
            return self.store.add_step(branch_id, "task", task, meta)

    # ------------------------------------------------------------------ tools
    def _prev_resident(self, head) -> set[int]:
        if head is None or head["type"] != "turn":
            return set()
        return set((head.get("meta") or {}).get("resident") or [])

    @staticmethod
    def _preview(text: str, limit: int = 160) -> str:
        one = re.sub(r"\s+", " ", text or "").strip()
        return one[:limit] + ("…" if len(one) > limit else "")

    def _ensure_resident(self, branch_id, tool, args, state, page, extra_event=None) -> bool:
        """确保页面常驻；不在常驻集则触发缺页换入并记录。返回是否发生缺页。"""
        manifest: Manifest = state["manifest"]
        pid = page["id"]
        if pid in manifest.resident_ids():
            return False
        new_manifest = self.vmm.fault_in(
            self.store, branch_id, state["head"], state["query"], pid, budget=state["budget"]
        )
        evicted = [x for x in manifest.resident_ids() if x not in new_manifest.resident_ids()]
        state["manifest"] = new_manifest
        fault = {"page_id": pid, "title": page["title"], "evicted": evicted}
        if extra_event:
            fault["reason"] = extra_event
        state["faults"].append(fault)
        self.store.log_event(
            "page_fault",
            branch_id=branch_id,
            page_id=pid,
            title=page["title"],
            evicted=evicted,
            reason=extra_event or "ctx.open",
        )
        return True

    def _fail(self, message: str) -> ToolOutcome:
        return ToolOutcome(text=json.dumps({"ok": False, "error": message}, ensure_ascii=False), data={"ok": False})

    def _call_tool(self, branch_id: str, tool: str, args: dict, state: dict) -> ToolOutcome:
        args = args or {}

        if tool == "ctx.search":
            query = str(args.get("query") or "")
            k = int(args.get("k") or 5)
            hits = self.search(query, k=k, branch_id=branch_id)
            text = json.dumps({"query": query, "hits": hits}, ensure_ascii=False)
            return ToolOutcome(text=text, data={"hits": hits, "query": query})

        if tool == "ctx.open":
            try:
                pid = int(args.get("page_id"))
            except (TypeError, ValueError):
                return self._fail("page_id 必须是整数")
            page = self.store.get_page(pid)
            if page is None or not page["alive"]:
                return self._fail(f"页面 {pid} 不存在或已归档")
            faulted = self._ensure_resident(branch_id, tool, args, state, page)
            self.store.touch_page(pid)
            return ToolOutcome(
                text=page["content"],
                data={"page_id": pid, "title": page["title"], "kind": page["kind"], "fault": faulted},
                ref_page_id=pid,
            )

        if tool == "ctx.remember":
            title = str(args.get("title") or "记忆片段")[:120]
            content = str(args.get("content") or "")
            if not content.strip():
                return self._fail("content 不能为空")
            try:
                importance = float(args.get("importance", 0.7))
            except (TypeError, ValueError):
                importance = 0.7
            importance = min(1.0, max(0.0, importance))
            head = state.get("head")
            page = self.store.add_page(
                "memory",
                title,
                content,
                importance=importance,
                origin_branch=branch_id,
                origin_step=head["id"] if head else None,
                meta={"type": "agent_memory"},
            )
            self.store.log_event(
                "memory_add",
                branch_id=branch_id,
                page_id=page["id"],
                title=title,
                dedup=not page["created"],
            )
            text = json.dumps(
                {"ok": True, "id": page["id"], "title": title, "deduplicated": not page["created"]},
                ensure_ascii=False,
            )
            return ToolOutcome(
                text=text,
                data={"page_id": page["id"], "title": title},
                ref_page_id=page["id"],
            )

        if tool == "ctx.recall":
            query = str(args.get("query") or "")
            k = int(args.get("k") or 5)
            hits = self.search(query, k=k, branch_id=branch_id, kinds=("memory",))
            text = json.dumps({"query": query, "hits": hits}, ensure_ascii=False)
            return ToolOutcome(text=text, data={"hits": hits, "query": query})

        if tool == "skill.list":
            items = [
                {"name": sk.name, "description": sk.description, "triggers": sk.triggers}
                for sk in self.skills.list()
            ]
            return ToolOutcome(text=json.dumps({"skills": items}, ensure_ascii=False), data={"skills": items})

        if tool == "skill.read":
            name = str(args.get("name") or "")
            skill = self.skills.get(name)
            if skill is None:
                return self._fail(f"未知技能: {name}")
            if not self.skills_synced:
                self.sync_skills()
            pid = self.skill_page_ids.get(name)
            page = self.store.get_page(pid) if pid else None
            if page is None:
                return self._fail(f"技能页面不存在: {name}")
            faulted = self._ensure_resident(branch_id, tool, args, state, page, extra_event="skill.read")
            self.store.touch_page(page["id"])
            return ToolOutcome(
                text=page["content"],
                data={"skill": name, "page_id": page["id"], "fault": faulted},
                ref_page_id=page["id"],
            )

        if tool == "skill.invoke":
            name = str(args.get("name") or "")
            if self.skills.get(name) is None:
                return self._fail(f"未知技能: {name}")
            call_args = {k: v for k, v in args.items() if k != "name"}
            result = self.skills.invoke(name, call_args)
            return ToolOutcome(text=json.dumps(result, ensure_ascii=False), data=result)

        return self._fail(f"未知工具: {tool}")

    # -------------------------------------------------------------- agent run
    def _query(self, task: str, history: list[dict]) -> str:
        parts = [task]
        if history:
            last = history[-1]
            if last.get("thought"):
                parts.append(str(last["thought"])[:120])
            if last.get("tool"):
                parts.append(str(last["tool"]) + " " + json.dumps(last.get("args") or {}, ensure_ascii=False)[:160])
        return " ".join(parts)

    def _finish(self, branch_id, head, query, thought, answer_text, manifest, budget) -> dict:
        resident = manifest.resident_ids()
        prev = self._prev_resident(head)
        with self.store.transaction():
            page = self.store.add_page(
                "answer",
                "最终答复",
                answer_text,
                importance=0.9,
                origin_branch=branch_id,
                origin_step=head["id"] if head else None,
            )
            meta = {
                "page_id": page["id"],
                "thought": thought,
                "resident": resident,
                "loaded": [x for x in resident if x not in prev],
                "evicted": [x for x in prev if x not in resident],
                "faults": [],
                "manifest": manifest.to_dict(),
                "query": query,
            }
            step = self.store.add_step(branch_id, "answer", answer_text, meta)
        return step

    def _commit_turn(self, branch_id, head, tool, args, thought, outcome, state, query) -> dict:
        """把工具调用的结果页面与 turn 步骤合并写入（在调用方的事务内执行）。"""
        manifest = state["manifest"]
        faults = state["faults"]
        resident = manifest.resident_ids()
        prev_resident = self._prev_resident(head)
        loaded = [pid for pid in resident if pid not in prev_resident]
        evicted = [pid for pid in prev_resident if pid not in resident]
        page_id = outcome.ref_page_id
        if page_id is None:
            page = self.store.add_page(
                "tool_result",
                f"{tool} 结果",
                outcome.text,
                importance=0.35,
                origin_branch=branch_id,
                origin_step=head["id"] if head else None,
            )
            page_id = page["id"]
        meta = {
            "page_id": page_id,
            "tool": tool,
            "args": args,
            "thought": thought,
            "result_preview": self._preview(outcome.text, 120),
            "faults": faults,
            "resident": resident,
            "loaded": loaded,
            "evicted": evicted,
            "manifest": manifest.to_dict(),
            "query": query,
        }
        return self.store.add_step(branch_id, "turn", thought or f"调用 {tool}", meta)

    def run_agent(self, branch_id, task, planner, max_steps=None, budget=None, on_step=None) -> dict | None:
        """在指定分支上运行一个规划器，直到产出最终答复或达到步数上限。"""
        budget = int(budget or self.budget)
        max_steps = int(max_steps or self.max_steps)
        if not self.skills_synced:
            self.sync_skills()
        self.ensure_task(branch_id, task)
        self.store.log_event("run_start", branch_id=branch_id, task=task[:80], planner=type(planner).__name__)

        last_result = None
        history: list[dict] = []
        final_step = None
        turns = 0

        while turns < max_steps:
            head = self.store.head_step(branch_id)
            query = self._query(task, history)
            manifest = self.vmm.assemble(self.store, branch_id, head, query, budget=budget)
            ctx = AgentContext(
                task=task,
                branch_id=branch_id,
                step_index=turns,
                manifest=manifest,
                resident_ids=manifest.resident_ids(),
                last_result=last_result,
                history=list(history),
                budget=budget,
                rendered_context=render_context(manifest, self.store),
                tools=TOOL_DOCS,
            )
            action = planner.next_action(ctx) or {}
            thought = str(action.get("thought", "")).strip()

            if action.get("final") is not None and not action.get("tool"):
                final_step = self._finish(
                    branch_id, head, query, thought, str(action["final"]), manifest, budget
                )
                if on_step:
                    on_step(final_step, self.store.branch(branch_id))
                break

            tool = action.get("tool")
            if not tool:
                final_step = self._finish(
                    branch_id, head, query, thought, thought or "（无动作）", manifest, budget
                )
                if on_step:
                    on_step(final_step, self.store.branch(branch_id))
                break

            args = action.get("args") if isinstance(action.get("args"), dict) else {}
            state = {
                "manifest": manifest,
                "faults": [],
                "query": query,
                "head": head,
                "budget": budget,
                "branch_id": branch_id,
            }
            if tool == "skill.invoke":
                # 子进程执行技能时不持有数据库写事务，返回后再合并提交
                outcome = self._call_tool(branch_id, tool, args, state)
                with self.store.transaction():
                    self.store.log_event("skill_call", branch_id=branch_id, skill=args.get("name"))
                    step = self._commit_turn(
                        branch_id, head, tool, args, thought, outcome, state, query
                    )
            elif tool in ("ctx.open", "ctx.remember", "skill.read"):
                # 写工具 + 缺页事件 + 步骤落库合并为一次事务提交
                with self.store.transaction():
                    outcome = self._call_tool(branch_id, tool, args, state)
                    step = self._commit_turn(
                        branch_id, head, tool, args, thought, outcome, state, query
                    )
            else:
                outcome = self._call_tool(branch_id, tool, args, state)
                with self.store.transaction():
                    step = self._commit_turn(
                        branch_id, head, tool, args, thought, outcome, state, query
                    )
            if on_step:
                on_step(step, self.store.branch(branch_id))
            history.append(
                {
                    "type": "turn",
                    "thought": thought,
                    "tool": tool,
                    "args": args,
                    "result": self._preview(outcome.text, 160),
                }
            )
            last_result = {"tool": tool, "args": args, "content": outcome.text, "data": outcome.data}
            turns += 1
        else:
            head = self.store.head_step(branch_id)
            query = self._query(task, history)
            manifest = self.vmm.assemble(self.store, branch_id, head, query, budget=budget)
            fallback = self._fallback_answer(task, history)
            final_step = self._finish(branch_id, head, query, "达到最大步数，生成阶段总结。", fallback, manifest, budget)
            if on_step:
                on_step(final_step, self.store.branch(branch_id))

        self.store.log_event(
            "run_end",
            branch_id=branch_id,
            steps=turns,
            final_step=final_step["id"] if final_step else None,
        )
        return final_step

    @staticmethod
    def _fallback_answer(task: str, history: list[dict]) -> str:
        lines = ["# 阶段总结", "", "本轮未在步数上限内完成全部推理，已完成动作如下：", ""]
        for item in history[-8:]:
            lines.append(f"- {item.get('tool')}：{str(item.get('thought') or '')[:80]}")
        return "\n".join(lines) if history else "# 阶段总结\n\n未能产生有效动作。"

    # ------------------------------------------------------- branches / fork
    def fork(self, parent_branch, name=None, at_step_id=None, meta=None) -> dict:
        parent = self.store.resolve_branch(parent_branch)
        if parent is None:
            raise KeyError(f"分支不存在: {parent_branch}")
        with self.store.transaction():
            branch = self.store.fork_branch(parent["id"], name=name, at_step_id=at_step_id, meta=meta)
            self.store.log_event(
                "fork",
                branch_id=branch["id"],
                parent_branch=parent["id"],
                at_step=at_step_id if at_step_id is not None else parent["head_step_id"],
            )
        return branch

    def rewind(self, branch, step_id) -> dict:
        b = self.store.resolve_branch(branch)
        if b is None:
            raise KeyError(f"分支不存在: {branch}")
        with self.store.transaction():
            branch = self.store.rewind_branch(b["id"], step_id)
            self.store.log_event("rewind", branch_id=b["id"], step_id=int(step_id))
        return branch

    def diff_branches(self, a_ref, b_ref) -> dict:
        a = self.store.resolve_branch(a_ref)
        b = self.store.resolve_branch(b_ref)
        if a is None or b is None:
            raise KeyError("分支不存在")
        sa = self.store.branch_chain(a["id"])
        sb = self.store.branch_chain(b["id"])
        i = 0
        while i < min(len(sa), len(sb)) and sa[i]["id"] == sb[i]["id"]:
            i += 1

        def brief(step):
            meta = step.get("meta") or {}
            return {
                "id": step["id"],
                "seq": step["seq"],
                "type": step["type"],
                "branch_id": step["branch_id"],
                "thought": meta.get("thought", ""),
                "tool": meta.get("tool"),
                "content_preview": step["content"][:200],
            }

        def pages_of(br):
            return [
                {"id": p["id"], "kind": p["kind"], "title": p["title"], "tokens": p["tokens"]}
                for p in self.store.list_pages(alive=True)
                if p.get("origin_branch") == br["id"]
            ]

        final_a = next((s["content"] for s in reversed(sa) if s["type"] == "answer"), None)
        final_b = next((s["content"] for s in reversed(sb) if s["type"] == "answer"), None)
        return {
            "a": {"id": a["id"], "name": a["name"], "score": a["score"]},
            "b": {"id": b["id"], "name": b["name"], "score": b["score"]},
            "common_prefix": i,
            "a_only": [brief(s) for s in sa[i:]],
            "b_only": [brief(s) for s in sb[i:]],
            "a_pages": pages_of(a),
            "b_pages": pages_of(b),
            "final_a": final_a,
            "final_b": final_b,
        }

    # ------------------------------------------------------------ tournament
    def run_tournament(
        self,
        base_branch,
        task,
        strategies,
        planner_factory,
        rubric_fn,
        max_steps=None,
        budget=None,
        adopt=True,
        on_step=None,
    ) -> dict:
        """从同一检查点分叉出多个候选分支并行推演（写时复制隔离），按评分量表选出冠军。"""
        base = self.store.resolve_branch(base_branch)
        if base is None:
            raise KeyError(f"分支不存在: {base_branch}")
        base_step = self.store.head_step(base["id"])
        tid = "t" + uuid.uuid4().hex[:8]
        max_steps = int(max_steps or self.max_steps)
        budget = int(budget or self.budget)
        candidates = []

        for strategy in strategies:
            name = self.store.unique_branch_name(f"{base['name']}~{strategy}")
            branch = self.fork(
                base["id"],
                name=name,
                meta={"strategy": strategy, "tournament": tid, "task": task},
            )
            planner = planner_factory(strategy)
            final = self.run_agent(
                branch["id"], task, planner, max_steps=max_steps, budget=budget, on_step=on_step
            )
            answer = final["content"] if final else ""
            rubric = rubric_fn(answer)
            self.store.update_branch(
                branch["id"],
                score=rubric["score"],
                status="candidate",
                meta_update={"strategy": strategy, "tournament": tid, "task": task, "rubric": rubric},
            )
            candidates.append(
                {
                    "branch_id": branch["id"],
                    "branch_name": name,
                    "strategy": strategy,
                    "score": rubric["score"],
                    "rubric": rubric,
                    "final_step_id": final["id"] if final else None,
                    "answer": answer,
                }
            )

        winner = max(candidates, key=lambda c: (c["score"], -list(strategies).index(c["strategy"])))
        self.store.update_branch(winner["branch_id"], status="champion")
        self.store.add_tournament(
            {
                "id": tid,
                "task": task,
                "base_branch": base["id"],
                "base_step_id": base_step["id"] if base_step else None,
                "winner_branch": winner["branch_id"],
                "candidates": candidates,
            }
        )
        if adopt:
            self.store.meta_set("active_branch", winner["branch_id"])
        self.store.log_event(
            "tournament",
            branch_id=winner["branch_id"],
            tournament_id=tid,
            winner=winner["branch_name"],
            scores={c["branch_name"]: c["score"] for c in candidates},
        )
        return {
            "id": tid,
            "task": task,
            "winner": winner,
            "candidates": candidates,
            "adopted": adopt,
            "base_branch": base["id"],
            "base_step_id": base_step["id"] if base_step else None,
        }


def branch_stats(store: Store, branch_id: str) -> dict:
    """统计一条分支的上下文虚拟内存指标。"""
    chain = store.branch_chain(branch_id)
    turns = faults = loaded_total = evicted_total = 0
    peak_tokens = 0
    util_sum, util_n = 0.0, 0
    budget = 0
    tools: dict[str, int] = {}
    for step in chain:
        meta = step.get("meta") or {}
        if step["type"] == "turn":
            turns += 1
            faults += len(meta.get("faults") or [])
            loaded_total += len(meta.get("loaded") or [])
            evicted_total += len(meta.get("evicted") or [])
            tool = meta.get("tool") or "?"
            tools[tool] = tools.get(tool, 0) + 1
        if step["type"] in ("turn", "answer") and isinstance(meta.get("manifest"), dict):
            man = meta["manifest"]
            used = int(man.get("used_tokens", 0))
            b = int(man.get("budget", 0))
            peak_tokens = max(peak_tokens, used)
            if b:
                util_sum += used / b
                util_n += 1
                budget = max(budget, b)
    lineage = set(store.lineage_branches(branch_id))
    memory_pages = len(
        [
            p
            for p in store.list_pages(kind="memory", alive=True)
            if p.get("origin_branch") in lineage
        ]
    )
    return {
        "steps": len(chain),
        "turns": turns,
        "faults": faults,
        "loaded": loaded_total,
        "evicted": evicted_total,
        "peak_tokens": peak_tokens,
        "budget": budget,
        "avg_utilization": round(util_sum / util_n, 3) if util_n else 0.0,
        "tools": tools,
        "memory_pages": memory_pages,
    }
