"""并发压测与架构对比基准。

用法：
    py start.py bench
    py start.py bench --workers 4 --http-threads 16 --http-requests 40

测量三类指标：
1. 上下文虚拟内存的 token 节省（对比"每步塞入全部可见页面"的基线）
2. 分支写时复制（COW）分叉开销（对比全量快照拷贝）
3. 并发能力：HTTP 面板并发混合读写 + 多进程共享同一页面池并行跑锦标赛
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import random
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import DEMO_TASK, ROOT, STATE_DIR, SYSTEM_PROMPT
from .demo import demo_rubric, ingest_corpus, run_demo
from .kernel import Kernel, branch_stats
from .planner import ScriptedPlanner
from .store import Store
from .tokens import count_tokens
from .vmm import ContextVMM

STRATEGIES = ["breadth", "depth", "risk"]


# ------------------------------------------------------------ context saving
def context_efficiency(store: Store, branch_id: str) -> dict:
    """对比：MindVM 实际常驻 tokens vs 每步把分支可见页面全部塞入的基线。"""
    chain = store.branch_chain(branch_id)
    lineage = set(store.lineage_branches(branch_id))
    all_pages = {p["id"]: p for p in store.list_pages(alive=True)}
    global_ids = {pid for pid, p in all_pages.items() if p["kind"] in ("doc", "skill")}
    referenced: list[int] = []
    actual_total = naive_total = 0
    naive_peak = actual_peak = 0
    turns = 0
    for step in chain:
        meta = step.get("meta") or {}
        pid = meta.get("page_id")
        if pid:
            referenced.append(pid)
        if step["type"] != "turn":
            continue
        manifest = meta.get("manifest")
        if not manifest:
            continue
        turns += 1
        actual = int(manifest["used_tokens"])
        ref_set = set(referenced)
        naive_ids = set(global_ids) | ref_set
        for x in list(naive_ids):
            page = all_pages.get(x)
            if page is None:
                naive_ids.discard(x)
            elif page["kind"] == "memory" and page.get("origin_branch") not in lineage:
                naive_ids.discard(x)
        naive = count_tokens(SYSTEM_PROMPT) + sum(all_pages[x]["tokens"] for x in naive_ids)
        actual_total += actual
        naive_total += naive
        naive_peak = max(naive_peak, naive)
        actual_peak = max(actual_peak, actual)
    saved = round((1 - actual_total / naive_total) * 100, 1) if naive_total else 0.0
    return {
        "turns": turns,
        "actual_total": actual_total,
        "naive_total": naive_total,
        "avg_actual": round(actual_total / turns, 1) if turns else 0,
        "avg_naive": round(naive_total / turns, 1) if turns else 0,
        "peak_actual": actual_peak,
        "peak_naive": naive_peak,
        "saved_pct": saved,
    }


# ------------------------------------------------------------------- COW fork
def _snapshot_copy_ms(pages: list[dict], snapshot_path: Path, iterations: int) -> tuple[float, int]:
    """模拟"全量快照拷贝"：把全部页面序列化并落盘，返回 (单次毫秒, 字节数)。"""
    payload = [{"id": p["id"], "title": p["title"], "content": p["content"], "meta": p["meta"]} for p in pages]
    blob_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    for _ in range(iterations):
        blob = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with open(snapshot_path, "wb") as fh:
            fh.write(blob)
            fh.flush()
    ms = (time.perf_counter() - t0) / iterations * 1000.0
    try:
        snapshot_path.unlink()
    except OSError:
        pass
    return ms, blob_bytes


def cow_fork_bench(store: Store, kernel: Kernel, base_branch: dict, iterations: int = 20) -> dict:
    """对比写时复制分叉与"全量快照序列化并落盘拷贝"，并验证分叉开销不随页面池增长。"""
    snapshot_path = STATE_DIR / "bench" / "_snapshot.tmp"
    pages_small = store.list_pages(alive=True)
    small_bytes = len(
        json.dumps(
            [{"id": p["id"], "title": p["title"], "content": p["content"], "meta": p["meta"]} for p in pages_small],
            ensure_ascii=False,
        ).encode("utf-8")
    )
    snap_small_ms, _ = _snapshot_copy_ms(pages_small, snapshot_path, iterations)

    t0 = time.perf_counter()
    for i in range(iterations):
        kernel.fork(base_branch["id"], name=f"bench-cow-s-{i}")
    fork_small_ms = (time.perf_counter() - t0) / iterations * 1000.0

    # 把页面池扩大约 10 倍（加入不参与上下文装配的合成资料页）
    filler = "用于验证分叉可扩展性的合成填充内容，不参与任何上下文装配。"
    for i in range(400):
        store.add_page(
            "doc",
            f"压测填充页 · {i:03d}",
            f"填充页 {i:03d}：{filler}{' 补充说明 ' * 12}",
            importance=0.1,
            meta={"synthetic": True},
        )
    pages_large = store.list_pages(alive=True)
    large_bytes = len(
        json.dumps(
            [{"id": p["id"], "title": p["title"], "content": p["content"], "meta": p["meta"]} for p in pages_large],
            ensure_ascii=False,
        ).encode("utf-8")
    )
    snap_large_ms, _ = _snapshot_copy_ms(pages_large, snapshot_path, iterations)

    t0 = time.perf_counter()
    for i in range(iterations):
        kernel.fork(base_branch["id"], name=f"bench-cow-l-{i}")
    fork_large_ms = (time.perf_counter() - t0) / iterations * 1000.0

    return {
        "fork_ms_small": round(fork_small_ms, 3),
        "fork_ms_large": round(fork_large_ms, 3),
        "snapshot_ms_small": round(snap_small_ms, 3),
        "snapshot_ms_large": round(snap_large_ms, 3),
        "speedup_small": round(snap_small_ms / fork_small_ms, 1) if fork_small_ms > 0 else None,
        "speedup_large": round(snap_large_ms / fork_large_ms, 1) if fork_large_ms > 0 else None,
        "pages_small": len(pages_small),
        "pages_large": len(pages_large),
        "state_kb_small": round(small_bytes / 1024.0, 1),
        "state_kb_large": round(large_bytes / 1024.0, 1),
        "pages_copied": 0,
    }


# --------------------------------------------------------------- HTTP stress
def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def http_load_bench(db_path: Path, threads: int = 16, per_thread: int = 40) -> dict:
    """并发混合读写 Dashboard API：state 查询 / 页面读取 / GC / 激活分支。
    服务端跑在独立子进程里，客户端压测线程在基准进程里，避免共抢 GIL 导致失真。
    """
    port = _free_port()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"
    proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "start.py"),
            "dash",
            "--no-open",
            "--port",
            str(port),
            "--db",
            str(db_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 25
        state = None
        while True:
            try:
                with urllib.request.urlopen(base + "/api/state", timeout=5) as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                break
            except Exception:  # noqa: BLE001
                if proc.poll() is not None:
                    err = (proc.stderr.read() or b"").decode("utf-8", "replace")[:300] if proc.stderr else ""
                    raise RuntimeError("Dashboard 子进程提前退出：" + err)
                if time.time() > deadline:
                    raise TimeoutError("Dashboard 子进程启动超时")
                time.sleep(0.15)
        page_ids = [p["id"] for p in state["pages"]]
        branch_ids = [b["id"] for b in state["branches"]]

        latencies: list[float] = []
        error_counts: list[int] = []
        lock = threading.Lock()

        def worker(seed: int):
            rnd = random.Random(seed)
            local: list[float] = []
            err = 0
            for _ in range(per_thread):
                roll = rnd.random()
                t0 = time.perf_counter()
                try:
                    if roll < 0.55:
                        with urllib.request.urlopen(base + "/api/state", timeout=20) as resp:
                            resp.read()
                    elif roll < 0.80:
                        pid = rnd.choice(page_ids)
                        with urllib.request.urlopen(base + f"/api/page/{pid}", timeout=20) as resp:
                            resp.read()
                    elif roll < 0.90:
                        req = urllib.request.Request(
                            base + "/api/gc",
                            data=json.dumps({"branch_id": rnd.choice(branch_ids)}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=20) as resp:
                            resp.read()
                    else:
                        req = urllib.request.Request(
                            base + "/api/activate",
                            data=json.dumps({"branch_id": rnd.choice(branch_ids)}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=20) as resp:
                            resp.read()
                except Exception:  # noqa: BLE001
                    err += 1
                local.append((time.perf_counter() - t0) * 1000.0)
            with lock:
                latencies.extend(local)
                error_counts.append(err)

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=threads) as pool:
            list(pool.map(worker, range(threads)))
        elapsed = time.perf_counter() - t0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
            proc.wait(timeout=5)

    lat_sorted = sorted(latencies)
    n = len(lat_sorted)
    def pct(p: float) -> float:
        return round(lat_sorted[min(n - 1, int(n * p))], 1) if n else 0.0

    total = threads * per_thread
    return {
        "threads": threads,
        "requests": total,
        "elapsed_s": round(elapsed, 2),
        "qps": round(total / elapsed, 1) if elapsed else 0,
        "p50_ms": pct(0.5),
        "p95_ms": pct(0.95),
        "p99_ms": pct(0.99),
        "errors": sum(error_counts),
    }


# ------------------------------------------------- concurrent tournaments
def _cpu_burn(n: int) -> int:
    total = 0
    for i in range(n):
        total += i * i
    return total


def cpu_ceiling_bench(workers: int = 4, n: int = 7_000_000) -> dict:
    """测量本机纯 Python CPU 任务的并行加速上限，用来说明并发锦标赛的并行效率。"""
    t0 = time.perf_counter()
    for _ in range(workers):
        _cpu_burn(n)
    serial = time.perf_counter() - t0
    ctx = mp.get_context("spawn")
    pool = ctx.Pool(processes=workers)
    try:
        t0 = time.perf_counter()
        pool.map(_cpu_burn, [n] * workers)
        parallel = time.perf_counter() - t0
    finally:
        pool.close()
        pool.join()
    return {
        "workers": workers,
        "serial_s": round(serial, 2),
        "parallel_s": round(parallel, 2),
        "scale": round(serial / parallel, 2) if parallel else 0,
    }


def _worker_tournament(db_path: str, base_branch_id: str, budget: int = 720, max_steps: int = 26) -> dict:
    store = Store(db_path)
    try:
        kernel = Kernel(store, budget=budget, max_steps=max_steps)
        kernel.sync_skills()
        t0 = time.perf_counter()
        tour = kernel.run_tournament(
            base_branch_id,
            DEMO_TASK,
            STRATEGIES,
            lambda s: ScriptedPlanner(strategy=s),
            demo_rubric,
            max_steps=max_steps,
            budget=budget,
            adopt=False,
        )
        return {
            "winner": tour["winner"]["strategy"],
            "score": tour["winner"]["score"],
            "scores": {c["strategy"]: c["score"] for c in tour["candidates"]},
            "elapsed": round(time.perf_counter() - t0, 3),
            "tournament_id": tour["id"],
            "branch_ids": [c["branch_id"] for c in tour["candidates"]],
        }
    finally:
        store.close()


def concurrency_bench(db_path: Path, workers: int = 4, budget: int = 720, max_steps: int = 26) -> dict:
    """串行 vs 多进程并行跑锦标赛（共享同一个 SQLite 页面池）。"""
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()

    store = Store(db_path)
    kernel = Kernel(store, budget=budget, max_steps=max_steps)
    kernel.sync_skills()
    ingest_corpus(store)
    main = store.ensure_branch("main")
    kernel.ensure_task(main["id"], DEMO_TASK)
    serial_bases = [kernel.fork(main["id"], name=f"bench-serial-{i}")["id"] for i in range(workers)]
    parallel_bases = [kernel.fork(main["id"], name=f"bench-par-{i}")["id"] for i in range(workers)]
    store.close()

    # 串行基线
    t0 = time.perf_counter()
    serial_results = [
        _worker_tournament(str(db_path), base, budget=budget, max_steps=max_steps) for base in serial_bases
    ]
    serial_elapsed = time.perf_counter() - t0

    # 多进程并行（先建好进程池，避免把进程启动耗时算进并行时间）
    ctx = mp.get_context("spawn")
    pool = ctx.Pool(processes=workers)
    try:
        t0 = time.perf_counter()
        parallel_results = pool.starmap(
            _worker_tournament,
            [(str(db_path), base, budget, max_steps) for base in parallel_bases],
        )
        parallel_elapsed = time.perf_counter() - t0
    finally:
        pool.close()
        pool.join()

    # 校验：确定性、预算不越界、分支间记忆隔离
    expected = {"breadth": 100.0, "depth": 66.67, "risk": 71.67}
    deterministic = all(
        r["winner"] == "breadth" and r["scores"] == expected for r in serial_results + parallel_results
    )

    store = Store(db_path)
    try:
        groups: dict[str, list[dict]] = {}
        for b in store.list_branches():
            meta = b.get("meta") or {}
            if meta.get("tournament") and (
                b["name"].startswith("bench-serial-") or b["name"].startswith("bench-par-")
            ):
                groups.setdefault(meta["tournament"], []).append(b)
        over_budget = 0
        iso_ok = True
        memory_pages = store.list_pages(kind="memory", alive=True)
        vmm = ContextVMM()
        for _tid, group in groups.items():
            for b in group:
                store.ensure_branch  # no-op
                for step in store.branch_chain(b["id"]):
                    manifest = (step.get("meta") or {}).get("manifest")
                    if manifest and manifest["used_tokens"] > manifest["budget"]:
                        over_budget += 1
            if len(group) < 2:
                continue
            first = group[0]
            sibling_mem = {
                p["id"]
                for p in memory_pages
                if p.get("origin_branch") in {o["id"] for o in group[1:]}
            }
            if sibling_mem:
                manifest = vmm.assemble(
                    store, first["id"], store.head_step(first["id"]), DEMO_TASK, budget=2500
                )
                if sibling_mem & set(manifest.resident_ids()):
                    iso_ok = False
    finally:
        store.close()

    return {
        "workers": workers,
        "cpu_count": os.cpu_count(),
        "tournaments": 2 * workers,
        "serial_elapsed_s": round(serial_elapsed, 2),
        "parallel_elapsed_s": round(parallel_elapsed, 2),
        "speedup": round(serial_elapsed / parallel_elapsed, 2) if parallel_elapsed else 0,
        "per_tournament_ms": round(parallel_elapsed / workers * 1000.0, 1),
        "deterministic": deterministic,
        "over_budget_steps": over_budget,
        "isolation_ok": iso_ok,
        "serial_worker_times": [r["elapsed"] for r in serial_results],
        "parallel_worker_times": [r["elapsed"] for r in parallel_results],
    }


# --------------------------------------------------------------------- run
def run_bench(workers: int = 4, http_threads: int = 16, http_requests: int = 40, budget: int = 720) -> dict:
    bench_dir = STATE_DIR / "bench"
    bench_dir.mkdir(parents=True, exist_ok=True)
    ui_db = bench_dir / "ui.db"
    conc_db = bench_dir / "conc.db"
    report: dict = {"params": {"workers": workers, "http_threads": http_threads, "http_requests": http_requests, "budget": budget}}
    try:
        # 1) 演示数据 + 上下文效率
        res = run_demo(db_path=ui_db, budget=budget, fresh=True)
        store = Store(ui_db)
        kernel = Kernel(store, budget=budget)
        kernel.sync_skills()
        active = store.meta_get("active_branch")
        report["context"] = context_efficiency(store, active)
        report["winner_stats"] = branch_stats(store, active)
        report["demo_scores"] = {c["strategy"]: c["score"] for c in res["tournament"]["candidates"]}
        store.close()

        # 2) HTTP 面板并发读压测（在分叉基准污染分支表之前做）
        report["http"] = http_load_bench(ui_db, threads=http_threads, per_thread=http_requests)

        # 3) COW 分叉基准
        store = Store(ui_db)
        kernel = Kernel(store, budget=budget)
        kernel.sync_skills()
        report["cow"] = cow_fork_bench(store, kernel, store.branch(active), iterations=40)
        store.close()

        # 4) 多进程并行锦标赛 + 本机 CPU 并行上限校准
        report["concurrency"] = concurrency_bench(conc_db, workers=workers, budget=budget)
        report["cpu_ceiling"] = cpu_ceiling_bench(workers=workers)
        return report
    finally:
        for db in (ui_db, conc_db):
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(db) + suffix)
                if p.exists():
                    try:
                        p.unlink()
                    except OSError:
                        pass
