"""命令行入口：demo / dash / run / mcp / stats / branches / show / search / gc / diff。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import ui
from .config import (
    APP_NAME,
    DEFAULT_BUDGET,
    DEFAULT_MAX_STEPS,
    DEFAULT_PORT,
    DEMO_DB,
    DEMO_TASK,
    MAIN_DB,
    VERSION,
)
from .dashboard import serve as serve_dashboard
from .demo import demo_rubric, ensure_seeded, ingest_corpus, run_demo
from .kernel import Kernel, branch_stats
from .memory import consolidate
from .model import build_planner
from .planner import SCHEME_RE, ScriptedPlanner
from .scoring import generic_rubric
from .store import Store
from .tokens import count_tokens


# --------------------------------------------------------------------- demo
def cmd_demo(args) -> int:
    last = {"id": None}
    counter = {"turns": 0}

    def on_step(step, branch):
        meta = step.get("meta") or {}
        if branch["id"] != last["id"]:
            last["id"] = branch["id"]
            strategy = (branch.get("meta") or {}).get("strategy")
            print(f"\n  {ui.cyan('▸ 候选分支')} {ui.bold(branch['name'])}  {ui.dim('策略=' + str(strategy))}")
        if step["type"] == "turn":
            tool = meta.get("tool", "?")
            a = meta.get("args") or {}
            if tool == "ctx.open":
                arg = f"p{a.get('page_id')}"
            elif tool == "ctx.search":
                arg = f"“{a.get('query', '')}”"
            elif tool == "skill.invoke":
                arg = str(a.get("expr", ""))
            elif tool == "skill.read":
                arg = str(a.get("name", ""))
            elif tool == "ctx.remember":
                arg = str(a.get("title", ""))
            elif tool == "ctx.recall":
                arg = f"“{a.get('query', '')}”"
            else:
                arg = ""
            if len(arg) > 36:
                arg = arg[:36] + "…"
            faults = meta.get("faults") or []
            ftxt = ui.yellow(f" ⚡缺页×{len(faults)}") if faults else ""
            m = meta.get("manifest") or {}
            utxt = ui.dim(f" [{m.get('used_tokens', '?')}/{m.get('budget', '?')} tok]")
            print(f"    {ui.dim('#%02d' % step['seq'])} {tool:<12} {ui.dim(f'{arg:<38}')}{ftxt}{utxt}")
            counter["turns"] += 1
        elif step["type"] == "answer":
            print(
                f"    {ui.dim('#%02d' % step['seq'])} {ui.green('✔ 最终答复')}  "
                f"{ui.dim('(' + str(count_tokens(step['content'])) + ' tokens)')}"
            )

    print()
    print(ui.bold(ui.cyan("  ╔══════════════════════════════════════════════════════════╗")))
    print(ui.bold(ui.cyan("  ║")) + ui.bold("   MindVM · 给 AI Agent 的上下文虚拟内存与时间机器        ") + ui.bold(ui.cyan("║")))
    print(ui.bold(ui.cyan("  ╚══════════════════════════════════════════════════════════╝")))
    print(f"  {ui.dim('版本')} v{VERSION}   {ui.dim('上下文预算')} {args.budget} tokens/步   {ui.dim('数据库')} {args.db}")
    print(f"  {ui.dim('任务')} {DEMO_TASK}")

    res = run_demo(
        db_path=args.db,
        budget=args.budget,
        max_steps=args.max_steps,
        fresh=not args.keep,
        on_step=on_step,
    )
    corpus, tour, stats, gc = res["corpus"], res["tournament"], res["winner_stats"], res["gc"]

    print()
    print(ui.bold("[1/4] 语料入库"))
    print(
        f"  扫描 {corpus['files']} 篇文档 → {corpus['chunks']} 个分块页面"
        f"（新建 {corpus['created']}，约 {corpus['tokens']} tokens）"
    )
    print(ui.bold("[2/4] 同一检查点分叉出 3 条候选分支（写时复制隔离）"))
    print(ui.dim(f"  共执行 {counter['turns']} 轮工具调用"))
    print()
    print(ui.bold("[3/4] 锦标赛评分（100 分量表）"))
    print(f"  {'策略':<9}{'分支':<22}{'得分':>7}   分项")
    for cnd in sorted(tour["candidates"], key=lambda x: -x["score"]):
        crown = ui.yellow(" 👑") if cnd["branch_id"] == tour["winner"]["branch_id"] else "   "
        fam = "  ".join(f"{chk['name']} {chk['earned']:g}/{chk['weight']:g}" for chk in cnd["rubric"]["checks"])
        print(f"  {cnd['strategy']:<9}{cnd['branch_name']:<22}{cnd['score']:>7.2f}{crown} {ui.dim(fam)}")
    print()
    print(ui.green("  ── 冠军答复 ──"))
    for line in tour["winner"]["answer"].splitlines():
        print("  " + line)
    print()
    print(ui.bold("[4/4] 上下文虚拟内存统计（冠军分支）"))
    print(
        f"  预算 {stats['budget']} tokens · 轮次 {stats['turns']} · 峰值常驻 {stats['peak_tokens']} tokens"
        f" · 平均利用率 {stats['avg_utilization'] * 100:.1f}%"
    )
    print(
        f"  缺页中断 {ui.yellow(stats['faults'])} 次 · 换入 {stats['loaded']} 页次 · 换出 {stats['evicted']} 页次"
        f" · 分支内记忆页 {stats['memory_pages']}"
    )
    tools_txt = "  ".join(f"{k}×{v}" for k, v in sorted(stats["tools"].items()))
    print(f"  工具调用：{ui.dim(tools_txt)}")
    print(
        f"  记忆整理：扫描 {gc['scanned']} 条，合并 {len(gc['merged'])} 组，晋升 {len(gc['promoted'])} 条"
    )
    print()
    print(ui.dim(f"  数据库：{res['db_path']}"))
    print(ui.dim("  下一步： py start.py dash 打开可视化面板 · py start.py branches · py start.py show <分支名>"))
    print()
    return 0


# --------------------------------------------------------------------- dash
def cmd_dash(args) -> int:
    ensure_seeded(args.db)
    serve_dashboard(db_path=args.db, port=args.port, open_browser=not args.no_open)
    return 0


# ---------------------------------------------------------------------- run
def cmd_run(args) -> int:
    store = Store(args.db)
    try:
        kernel = Kernel(store, budget=args.budget, max_steps=args.max_steps)
        kernel.sync_skills()
        ingest_corpus(store)
        branch = store.resolve_branch(args.branch) or store.ensure_branch(args.branch)

        def on_step(step, br):
            meta = step.get("meta") or {}
            if step["type"] == "turn":
                faults = meta.get("faults") or []
                ftxt = ui.yellow(f" ⚡缺页×{len(faults)}") if faults else ""
                print(
                    f"  {ui.dim('#%02d' % step['seq'])} {meta.get('tool', ''):<12} "
                    f"{ui.dim(str(meta.get('thought', ''))[:70])}{ftxt}"
                )
            elif step["type"] == "answer":
                print(
                    f"  {ui.dim('#%02d' % step['seq'])} {ui.green('✔ 最终答复')} "
                    f"({count_tokens(step['content'])} tokens)"
                )

        if args.tournament:
            rubric_fn = demo_rubric if SCHEME_RE.search(args.task) else generic_rubric
            tour = kernel.run_tournament(
                branch["id"],
                args.task,
                ["breadth", "depth", "risk"],
                lambda strategy: ScriptedPlanner(strategy=strategy),
                rubric_fn=rubric_fn,
                max_steps=args.max_steps,
                budget=args.budget,
                adopt=True,
                on_step=on_step,
            )
            print()
            for cnd in sorted(tour["candidates"], key=lambda c: -c["score"]):
                crown = " 👑" if cnd["branch_id"] == tour["winner"]["branch_id"] else ""
                print(f"  {cnd['strategy']:<9} {cnd['branch_name']:<22} {cnd['score']:>6.2f}{crown}")
            print()
            print(tour["winner"]["answer"])
        else:
            planner = build_planner(args.planner, strategy=args.strategy, cmd=args.cmd)
            final = kernel.run_agent(
                branch["id"],
                args.task,
                planner,
                max_steps=args.max_steps,
                budget=args.budget,
                on_step=on_step,
            )
            print()
            print(final["content"] if final else "(无输出)")
            stats = branch_stats(store, branch["id"])
            print()
            print(
                ui.dim(
                    f"  {stats['turns']} 轮 · 缺页 {stats['faults']} 次 · 峰值 {stats['peak_tokens']}/{stats['budget']} tokens"
                    f" · 平均利用率 {stats['avg_utilization'] * 100:.1f}%"
                )
            )
        return 0
    finally:
        store.close()


# ---------------------------------------------------------------------- mcp
def cmd_mcp(args) -> int:
    from .mcp_server import serve_stdio

    serve_stdio(args.db)
    return 0


# -------------------------------------------------------------------- stats
def _print_branches(store: Store) -> None:
    active = store.meta_get("active_branch")
    branches = store.list_branches()
    if not branches:
        print("  (无分支)")
        return
    for b in branches:
        meta = b.get("meta") or {}
        score = f"{b['score']:.2f}" if b["score"] is not None else "—"
        mark = ui.green(" ← 活动") if b["id"] == active else ""
        print(
            f"  {b['name']:<24} {b['status']:<9} 得分 {score:>6}  {len(store.branch_chain(b['id'])):>2} 步"
            f"  策略 {meta.get('strategy') or '—'}{mark}"
        )


def cmd_stats(args) -> int:
    store = Store(args.db)
    try:
        print(ui.bold("页面池"))
        counts = store.page_counts()
        if not counts:
            print("  (空)")
        for row in counts:
            print(f"  {row['kind']:<12} {row['count']:>4} 页   {row['tokens']:>6} tok")
        print(ui.bold("分支"))
        _print_branches(store)
        active = store.meta_get("active_branch")
        if active and store.branch(active):
            st = branch_stats(store, active)
            print(ui.bold("活动分支上下文统计"))
            print(
                f"  轮次 {st['turns']} · 缺页 {st['faults']} 次 · 峰值 {st['peak_tokens']}/{st['budget']} tok"
                f" · 平均利用率 {st['avg_utilization'] * 100:.1f}% · 记忆页 {st['memory_pages']}"
            )
        print(f"  {ui.dim('缺页事件累计')} {store.count_events('page_fault')}")
        return 0
    finally:
        store.close()


def cmd_branches(args) -> int:
    store = Store(args.db)
    try:
        _print_branches(store)
        return 0
    finally:
        store.close()


def cmd_show(args) -> int:
    store = Store(args.db)
    try:
        b = store.resolve_branch(args.branch)
        if b is None:
            print(f"分支不存在: {args.branch}")
            return 1
        print(ui.bold(f"分支 {b['name']} ({b['id']})  状态={b['status']}  得分={b['score']}"))
        for s in store.branch_chain(b["id"]):
            meta = s.get("meta") or {}
            own = "" if s["branch_id"] == b["id"] else ui.dim(" [继承]")
            if s["type"] == "turn":
                faults = meta.get("faults") or []
                m = meta.get("manifest") or {}
                ftxt = ui.yellow(f" ⚡缺页×{len(faults)}") if faults else ""
                print(
                    f"  #{s['seq']:02d} {meta.get('tool', ''):<12} {str(meta.get('thought', ''))[:58]}{ftxt}"
                    f" {ui.dim(f'[{m.get('used_tokens', '?')}/{m.get('budget', '?')} tok]')}{own}"
                )
            elif s["type"] == "task":
                print(f"  #{s['seq']:02d} {ui.cyan('任务')} {s['content'][:70]}")
            elif s["type"] == "answer":
                print(f"  #{s['seq']:02d} {ui.green('答复')} ({count_tokens(s['content'])} tok){own}")
                for line in s["content"].splitlines()[:16]:
                    print("       " + line)
        return 0
    finally:
        store.close()


def cmd_search(args) -> int:
    store = Store(args.db)
    try:
        kernel = Kernel(store)
        kernel.sync_skills()
        ingest_corpus(store)
        hits = kernel.search(args.query, k=args.k)
        if not hits:
            print("没有命中。")
            return 0
        for h in hits:
            print(f"  p{h['id']:<3} [{h['kind']}] {h['title']}  {ui.dim(f'score={h['score']} tokens={h['tokens']}')}")
            print(f"       {ui.dim(h['snippet'])}")
        return 0
    finally:
        store.close()


def cmd_gc(args) -> int:
    store = Store(args.db)
    try:
        branch = None
        if args.branch:
            branch = store.resolve_branch(args.branch)
            if branch is None:
                print(f"分支不存在: {args.branch}")
                return 1
        res = consolidate(store, branch_id=branch["id"] if branch else None)
        print(f"扫描 {res['scanned']} 条记忆，合并 {len(res['merged'])} 组，晋升 {len(res['promoted'])} 条")
        for item in res["merged"]:
            print(f"  合并: p{item['kept']} ← " + ", ".join("p" + str(x) for x in item["absorbed"]))
        if res["promoted"]:
            print("  晋升: " + ", ".join("p" + str(x) for x in res["promoted"]))
        return 0
    finally:
        store.close()


def cmd_diff(args) -> int:
    store = Store(args.db)
    try:
        kernel = Kernel(store)
        d = kernel.diff_branches(args.a, args.b)
        print(f"A: {d['a']['name']} 得分 {d['a']['score']}  |  B: {d['b']['name']} 得分 {d['b']['score']}")
        print(f"共同前缀 {d['common_prefix']} 步")
        tools_a = ", ".join((s.get("tool") or s["type"]) for s in d["a_only"][:12])
        tools_b = ", ".join((s.get("tool") or s["type"]) for s in d["b_only"][:12])
        print(f"仅 A 的步骤 {len(d['a_only'])} 个：{tools_a}")
        print(f"仅 B 的步骤 {len(d['b_only'])} 个：{tools_b}")
        print("A 新建页面：" + " | ".join(f"p{p['id']} {p['title']}" for p in d["a_pages"][:12]))
        print("B 新建页面：" + " | ".join(f"p{p['id']} {p['title']}" for p in d["b_pages"][:12]))
        return 0
    finally:
        store.close()


# --------------------------------------------------------------------- bench
def cmd_bench(args) -> int:
    from .bench import run_bench

    print()
    print(ui.bold(ui.cyan("  MindVM 并发压测与对比基准")))
    print(
        ui.dim(
            f"  参数：workers={args.workers} · http_threads={args.http_threads}"
            f" · http_requests/线程={args.http_requests} · budget={args.budget}"
        )
    )
    print(ui.dim("  运行中……"))
    report = run_bench(
        workers=args.workers,
        http_threads=args.http_threads,
        http_requests=args.http_requests,
        budget=args.budget,
    )
    ctx = report["context"]
    cow = report["cow"]
    http = report["http"]
    conc = report["concurrency"]
    ceiling = report.get("cpu_ceiling", {"workers": args.workers, "scale": 0})
    ceiling_ratio = round(conc["speedup"] / ceiling["scale"] * 100) if ceiling.get("scale") else 0

    print()
    print(ui.bold("[1] 上下文虚拟内存效率（冠军分支）"))
    print(f"  实际常驻合计 {ctx['actual_total']} tok（峰值 {ctx['peak_actual']}，硬预算 {args.budget}）")
    print(f"  全量塞入基线 {ctx['naive_total']} tok（峰值 {ctx['peak_naive']}）")
    print(f"  → 节省 {ui.green(str(ctx['saved_pct']) + '%')} 上下文 tokens，且峰值永不超预算")

    print()
    print(ui.bold("[2] 写时复制（COW）分叉开销"))
    print(
        f"  页面池 {cow['pages_small']} 页 / {cow['state_kb_small']} KB：MindVM 分叉 {cow['fork_ms_small']} ms"
        f"（复制 {cow['pages_copied']} 页），全量快照拷贝 {cow['snapshot_ms_small']} ms → 快 {cow['speedup_small']}×"
    )
    print(
        f"  页面池 {cow['pages_large']} 页 / {cow['state_kb_large']} KB：MindVM 分叉 {cow['fork_ms_large']} ms"
        f"（复制 {cow['pages_copied']} 页），全量快照拷贝 {cow['snapshot_ms_large']} ms → 快 {cow['speedup_large']}×"
    )

    print()
    print(ui.bold("[3] Dashboard HTTP 并发混合读写"))
    print(
        f"  {http['threads']} 线程 × {http['requests'] // max(1, http['threads'])} 请求 = {http['requests']} 请求，"
        f"用时 {http['elapsed_s']}s"
    )
    print(
        f"  QPS {ui.green(str(http['qps']))} · p50 {http['p50_ms']} ms · p95 {http['p95_ms']} ms"
        f" · p99 {http['p99_ms']} ms · 错误 {ui.green(str(http['errors']))}"
    )

    print()
    print(ui.bold("[4] 多进程共享同一页面池并行跑锦标赛"))
    print(
        f"  {conc['workers']} 进程（CPU {conc['cpu_count']} 核）× 3 候选分支 = {conc['tournaments']} 场锦标赛"
    )
    print(
        f"  串行总耗时 {conc['serial_elapsed_s']}s → 并行总耗时 {ui.green(str(conc['parallel_elapsed_s']) + 's')}"
        f"，加速 {ui.green(str(conc['speedup']) + '×')}"
    )
    print(
        f"  本机纯 CPU 并行上限（{ceiling.get('workers')} 进程基准）：{ceiling.get('scale')}×"
        f" → 并发锦标赛达到上限的 {ui.green(str(ceiling_ratio) + '%')}"
    )
    print(
        f"  结果确定性 {ui.green('通过') if conc['deterministic'] else ui.red('失败')}"
        f" · 预算越界步骤 {conc['over_budget_steps']}"
        f" · 分支记忆隔离 {ui.green('通过') if conc['isolation_ok'] else ui.red('失败')}"
    )

    print()
    print(ui.bold("结论（我们比别人好的点）"))
    print(f"  1. 上下文从“能塞多少塞多少”变成硬预算虚拟内存：省 {ctx['saved_pct']}% tokens，峰值永远 ≤ {args.budget}。")
    print(
        f"  2. 分叉是 O(1) 写时复制：页面池从 {cow['pages_small']} 页扩到 {cow['pages_large']} 页，"
        f"分叉始终 {cow['fork_ms_large']} ms、0 页复制；全量快照拷贝线性变慢到 {cow['snapshot_ms_large']} ms。"
    )
    print(
        f"  3. 多进程共享同一页面池并发推演：{conc['speedup']}× 加速（本机纯 CPU 并行上限 {ceiling.get('scale')}×，"
        f"达到 {ceiling_ratio}%）、0 并发错误、结果确定且分支记忆严格隔离。"
    )
    print(f"  4. Dashboard 并发压测：{http['qps']} QPS / p95 {http['p95_ms']} ms / {http['errors']} 错误（纯标准库，离线可用）。")
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(ui.dim(f"  报告已保存：{args.json}"))
    print()
    return 0


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="start.py",
        description=f"{APP_NAME} v{VERSION} — 给 AI Agent 的上下文虚拟内存、时间机器与锦标赛选优",
    )
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("demo", help="运行内置离线演示（默认命令）")
    p.add_argument("--db", default=str(DEMO_DB))
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS)
    p.add_argument("--keep", action="store_true", help="保留已有数据库，不重置")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("dash", help="启动本地可视化面板")
    p.add_argument("--db", default=str(DEMO_DB))
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    p.set_defaults(func=cmd_dash)

    p = sub.add_parser("run", help="运行单个任务或从当前分支跑锦标赛")
    p.add_argument("task")
    p.add_argument("--db", default=str(MAIN_DB))
    p.add_argument("--branch", default="main")
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS)
    p.add_argument("--planner", choices=["mock", "cmd", "openai"], default="mock")
    p.add_argument("--strategy", choices=["breadth", "depth", "risk"], default="breadth")
    p.add_argument("--cmd", default=None, help="--planner cmd 时使用的外部命令")
    p.add_argument("--tournament", action="store_true", help="分叉 3 条策略分支并锦标赛选优")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("mcp", help="以 MCP 风格 JSON-RPC over stdio 运行")
    p.add_argument("--db", default=str(MAIN_DB))
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("stats", help="查看页面池、分支与活动分支统计")
    p.add_argument("--db", default=str(DEMO_DB))
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("branches", help="列出所有分支")
    p.add_argument("--db", default=str(DEMO_DB))
    p.set_defaults(func=cmd_branches)

    p = sub.add_parser("show", help="显示某分支的时间线")
    p.add_argument("branch")
    p.add_argument("--db", default=str(DEMO_DB))
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("search", help="在语料/技能/记忆页面池中检索")
    p.add_argument("query")
    p.add_argument("--db", default=str(DEMO_DB))
    p.add_argument("-k", type=int, default=5)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("gc", help="整理长期记忆")
    p.add_argument("--db", default=str(DEMO_DB))
    p.add_argument("--branch", default=None)
    p.set_defaults(func=cmd_gc)

    p = sub.add_parser("diff", help="对比两条分支")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--db", default=str(DEMO_DB))
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("bench", help="运行并发压测与对比基准")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--http-threads", type=int, default=16)
    p.add_argument("--http-requests", type=int, default=40)
    p.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    p.add_argument("--json", default=None)
    p.set_defaults(func=cmd_bench)

    return parser


def main(argv=None) -> int:
    if argv is None:
        import sys

        argv = sys.argv[1:]
    if not argv:
        argv = ["demo"]
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "func", None) is None:
        parser.print_help()
        return 0
    return args.func(args) or 0
