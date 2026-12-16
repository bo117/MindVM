"""MindVM 核心测试：分词/检索、去重、虚拟内存预算、分叉隔离、锦标赛、技能、GC。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mindvm.config import CORPUS_DIR, DEMO_TASK, VmmConfig  # noqa: E402
from mindvm.demo import demo_rubric, ingest_corpus, run_demo, split_doc  # noqa: E402
from mindvm.kernel import Kernel  # noqa: E402
from mindvm.memory import consolidate  # noqa: E402
from mindvm.search import BM25Index, tokenize  # noqa: E402
from mindvm.skills import SkillRegistry  # noqa: E402
from mindvm.store import Store  # noqa: E402
from mindvm.tokens import count_tokens  # noqa: E402
from mindvm.vmm import ContextVMM  # noqa: E402


class CoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = ROOT / ".tmp"
        base.mkdir(exist_ok=True)
        cls.tmp = Path(tempfile.mkdtemp(prefix="core_", dir=str(base)))
        cls.skills = SkillRegistry(ROOT / "skills")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------------------- basics
    def test_token_estimator(self):
        self.assertEqual(count_tokens(""), 0)
        self.assertEqual(count_tokens("你好世界"), 4)
        self.assertEqual(count_tokens("hello"), 2)
        self.assertGreater(count_tokens("hello 世界"), count_tokens("hello"))

    def test_tokenize_bm25_chinese_english(self):
        toks = tokenize("微电网的成本")
        self.assertIn("微电", toks)
        self.assertIn("成本", toks)
        store = Store(self.tmp / "bm25.db")
        try:
            store.add_page("doc", "方案档案 · 微电网 / 成本与效益", "方案：微电网\n投资额：14.8 亿元")
            store.add_page("doc", "方案档案 · 热泵改造 / 成本与效益", "方案：热泵改造\n投资额：7.5 亿元")
            index = BM25Index(store.list_pages(alive=True))
            hits = index.search("微电网 投资额")
            self.assertTrue(hits)
            top = store.get_page(hits[0]["id"])
            self.assertIn("微电网", top["title"])
            self.assertGreater(index.score_all("微电网")[hits[0]["id"]], 0.0)
        finally:
            store.close()

    def test_page_dedupe_and_revive(self):
        store = Store(self.tmp / "dedupe.db")
        try:
            r1 = store.add_page("memory", "标题一", "完全相同的正文内容")
            r2 = store.add_page("memory", "标题二", "完全相同的正文内容")
            self.assertTrue(r1["created"])
            self.assertFalse(r2["created"])
            self.assertEqual(r1["id"], r2["id"])
            store.set_page_flags(r1["id"], alive=0, merged_into=99)
            r3 = store.add_page("memory", "标题三", "完全相同的正文内容")
            self.assertEqual(r3["id"], r1["id"])
            self.assertTrue(r3["revived"])
            self.assertEqual(store.get_page(r1["id"])["alive"], 1)
        finally:
            store.close()

    # -------------------------------------------------------------- corpus
    def test_split_doc_and_ingest(self):
        chunks = split_doc("# 总标题\n\n导语\n\n## 小节一\n内容一\n\n## 小节二\n内容二\n")
        self.assertEqual([t for t, _ in chunks], ["总标题", "总标题 · 小节一", "总标题 · 小节二"])
        self.assertIn("导语", chunks[0][1])
        self.assertIn("内容一", chunks[1][1])
        store = Store(self.tmp / "ingest.db")
        try:
            info = ingest_corpus(store, CORPUS_DIR)
            self.assertEqual(info["files"], 10)
            self.assertEqual(info["chunks"], 10)
            self.assertEqual(info["created"], 10)
            again = ingest_corpus(store, CORPUS_DIR)
            self.assertEqual(again["created"], 0)
        finally:
            store.close()

    # ----------------------------------------------------------------- vmm
    def test_vmm_budget_invariant_and_task_resident(self):
        store = Store(self.tmp / "vmm.db")
        try:
            kernel = Kernel(store, budget=300)
            kernel.sync_skills()
            ingest_corpus(store)
            main = store.ensure_branch("main")
            task_step = kernel.ensure_task(main["id"], DEMO_TASK)
            manifest = kernel.vmm.assemble(store, main["id"], task_step, DEMO_TASK, budget=300)
            self.assertLessEqual(manifest.used_tokens, 300)
            self.assertGreater(manifest.used_tokens, 0)
            self.assertIn(task_step["meta"]["page_id"], manifest.resident_ids())
            self.assertEqual(manifest.entries[0].reason, "task")
            # 预算极小时仍不超过预算（只保留放得下的页面）
            tiny = kernel.vmm.assemble(store, main["id"], task_step, DEMO_TASK, budget=150)
            self.assertLessEqual(tiny.used_tokens, 150)
            with self.assertRaises(ValueError):
                kernel.vmm.assemble(store, main["id"], task_step, DEMO_TASK, budget=10)
        finally:
            store.close()

    # ----------------------------------------------------- fork / rewind / diff
    def test_fork_isolation_rewind_and_diff(self):
        store = Store(self.tmp / "fork.db")
        try:
            kernel = Kernel(store, budget=600)
            kernel.sync_skills()
            ingest_corpus(store)
            main = store.ensure_branch("main")
            task = kernel.ensure_task(main["id"], DEMO_TASK)
            child = kernel.fork(main["id"], name="child")
            self.assertEqual(child["parent_id"], main["id"])
            self.assertEqual(child["head_step_id"], task["id"])

            mem = store.add_page(
                "memory",
                "child 专属记忆",
                "只有 child 分支可见的秘密：微电网 回收期 3.7 年",
                importance=0.8,
                origin_branch=child["id"],
            )
            query = "微电网 回收期 秘密"
            m_main = kernel.vmm.assemble(store, main["id"], store.head_step(main["id"]), query, budget=2000)
            m_child = kernel.vmm.assemble(store, child["id"], store.head_step(child["id"]), query, budget=2000)
            self.assertNotIn(mem["id"], m_main.resident_ids())
            self.assertIn(mem["id"], m_child.resident_ids())

            s1 = store.add_step(child["id"], "turn", "第一步", {"page_id": mem["id"], "resident": [mem["id"]]})
            s2 = store.add_step(child["id"], "turn", "第二步", {"page_id": mem["id"], "resident": [mem["id"]]})
            self.assertEqual(store.head_step(child["id"])["id"], s2["id"])
            kernel.rewind(child["id"], s1["id"])
            self.assertEqual(store.head_step(child["id"])["id"], s1["id"])

            other = kernel.fork(main["id"], name="other")
            other_step = store.add_step(other["id"], "turn", "别的分支", {"page_id": mem["id"], "resident": []})
            with self.assertRaises(ValueError):
                store.rewind_branch(child["id"], other_step["id"])

            diff = kernel.diff_branches(main["id"], child["id"])
            self.assertEqual(diff["common_prefix"], 1)
            self.assertEqual(len(diff["a_only"]), 0)
            self.assertEqual(len(diff["b_only"]), 1)
            self.assertIn(mem["id"], [p["id"] for p in diff["b_pages"]])
            self.assertNotIn(mem["id"], [p["id"] for p in diff["a_pages"]])
        finally:
            store.close()

    # ---------------------------------------------------------- demo e2e
    def test_demo_tournament_end_to_end(self):
        db = self.tmp / "demo.db"
        res = run_demo(db_path=db, budget=720, max_steps=26, fresh=True)
        tour = res["tournament"]
        scores = {c["strategy"]: c["score"] for c in tour["candidates"]}
        self.assertEqual(tour["winner"]["strategy"], "breadth")
        self.assertEqual(scores["breadth"], 100.0)
        self.assertLess(scores["depth"], 100.0)
        self.assertLess(scores["risk"], 100.0)
        self.assertGreater(scores["risk"], scores["depth"])

        stats = res["winner_stats"]
        self.assertGreaterEqual(stats["faults"], 1)
        self.assertLessEqual(stats["peak_tokens"], 720)
        self.assertGreater(stats["peak_tokens"], 600)
        self.assertEqual(stats["turns"], 22)
        self.assertGreaterEqual(res["corpus"]["created"], 10)

        store = Store(db)
        try:
            active = store.meta_get("active_branch")
            self.assertEqual(active, tour["winner"]["branch_id"])
            chain = store.branch_chain(active)
            self.assertEqual(chain[0]["type"], "task")
            self.assertEqual(chain[-1]["type"], "answer")
            for step in chain:
                manifest = (step.get("meta") or {}).get("manifest")
                if manifest:
                    self.assertLessEqual(manifest["used_tokens"], manifest["budget"])
                    self.assertIn("entries", manifest)

            breadth_id = next(c["branch_id"] for c in tour["candidates"] if c["strategy"] == "breadth")
            risk_id = next(c["branch_id"] for c in tour["candidates"] if c["strategy"] == "risk")
            risk_mems = {p["id"] for p in store.list_pages(kind="memory") if p["origin_branch"] == risk_id}
            self.assertGreaterEqual(len(risk_mems), 2)
            manifest = ContextVMM(VmmConfig()).assemble(
                store, breadth_id, store.head_step(breadth_id), DEMO_TASK, budget=2000
            )
            self.assertFalse(risk_mems & set(manifest.resident_ids()))

            breadth_chain = store.branch_chain(breadth_id)
            risk_chain = store.branch_chain(risk_id)
            self.assertEqual(breadth_chain[0]["id"], risk_chain[0]["id"])
            self.assertEqual(breadth_chain[0]["type"], "task")
            self.assertEqual(breadth_chain[1]["meta"]["tool"], "ctx.search")
            self.assertEqual(risk_chain[1]["meta"]["tool"], "ctx.search")

            # 分支内记忆页数：breadth 3 条、risk 2 条
            breadth_mems = [p for p in store.list_pages(kind="memory") if p["origin_branch"] == breadth_id]
            self.assertEqual(len(breadth_mems), 3)
        finally:
            store.close()

    def test_demo_rubric_partial_and_full(self):
        full = (
            "# 标题\n\n## 结论\n建议优先投资「微电网」方案，海绵街区、微电网、热泵改造三者中回收期 3.7、4.0、5.0 年；"
            "年度可投资金 15 亿元、回收期不超过 5 年、年减碳量不低于 5 万吨。[p1][p2][p3][p4]\n- 列表\n- 列表"
        )
        r_full = demo_rubric(full)
        self.assertEqual(r_full["score"], 100.0)
        partial = "# 标题\n\n微电网 回收期 3.7 年，但没有覆盖全部方案。"
        r_part = demo_rubric(partial)
        self.assertLess(r_part["score"], 50.0)
        self.assertEqual(len(r_full["checks"]), 6)

    # ----------------------------------------------------------------- gc
    def test_memory_gc_merge_and_promote(self):
        store = Store(self.tmp / "gc.db")
        try:
            branch = store.ensure_branch("main")
            p1 = store.add_page(
                "memory",
                "微电网指标",
                "微电网 回收期 3.7 年 风险等级 中 减碳量 6.8 万吨",
                importance=0.8,
                origin_branch=branch["id"],
            )
            p2 = store.add_page(
                "memory",
                "微电网指标重复",
                "微电网 回收期 3.7 年 风险等级 中 减碳量 6.8 万吨 补充",
                importance=0.7,
                origin_branch=branch["id"],
            )
            p3 = store.add_page(
                "memory",
                "热泵指标",
                "热泵改造 回收期 5.0 年 风险等级 低 减碳量 5.4 万吨",
                importance=0.75,
                origin_branch=branch["id"],
            )
            res = consolidate(store, branch_id=branch["id"])
            self.assertEqual(len(res["merged"]), 1)
            merged = res["merged"][0]
            kept, absorbed = merged["kept"], merged["absorbed"]
            self.assertEqual(kept, p1["id"])
            self.assertIn(p2["id"], absorbed)
            dead = store.get_page(p2["id"])
            self.assertEqual(dead["alive"], 0)
            self.assertEqual(dead["merged_into"], p1["id"])
            alive_ids = [p["id"] for p in store.list_pages(kind="memory", alive=True)]
            self.assertEqual(sorted(alive_ids), sorted([p1["id"], p3["id"]]))

            for _ in range(3):
                store.touch_page(p3["id"])
            res2 = consolidate(store, branch_id=branch["id"])
            self.assertIn(p3["id"], res2["promoted"])
            self.assertGreater(store.get_page(p3["id"])["importance"], 0.75)
            # 第二次运行不再重复合并
            self.assertEqual(len(res2["merged"]), 0)
        finally:
            store.close()

    # --------------------------------------------------------------- skills
    def test_skill_calc_subprocess(self):
        skill = self.skills.get("calc")
        self.assertIsNotNone(skill)
        self.assertEqual(self.skills.invoke("calc", {"expr": "14.8 / 4.0"})["result"], "3.7")
        self.assertEqual(self.skills.invoke("calc", {"expr": "9.6 / 2.4"})["result"], "4.0")
        self.assertEqual(self.skills.invoke("calc", {"expr": "7.5 / 1.5"})["result"], "5.0")
        self.assertEqual(self.skills.invoke("calc", {"expr": "(2 + 3) * 4"})["result"], "20")
        bad = self.skills.invoke("calc", {"expr": "1 / 0"})
        self.assertFalse(bad["ok"])
        self.assertIn("除数", bad["error"])
        unsafe = self.skills.invoke("calc", {"expr": "__import__('os').system('echo pwn')"})
        self.assertFalse(unsafe["ok"])
        missing = self.skills.invoke("nope", {})
        self.assertFalse(missing["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
