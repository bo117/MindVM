"""本地可视化 Dashboard：纯标准库 HTTP 服务 + 单页前端（无外部依赖）。"""

from __future__ import annotations

import json
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import APP_NAME, DEFAULT_BUDGET, DEFAULT_PORT, DEMO_DB, DEMO_TASK, VERSION, WEB_DIR
from .demo import demo_rubric
from .kernel import Kernel
from .memory import consolidate
from .planner import SCHEME_RE, ScriptedPlanner
from .scoring import generic_rubric
from .store import Store


class DashboardApp:
    """Dashboard 的数据与操作层（HTTP 无关，便于测试）。"""

    def __init__(self, db_path=DEMO_DB, budget: int = DEFAULT_BUDGET):
        self.db_path = str(db_path)
        self.store = Store(db_path)
        self.kernel = Kernel(self.store, budget=budget)
        self.kernel.sync_skills()
        self._tournament_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._state_cache: dict[str, tuple[float, str]] = {}
        self._state_ttl = 0.5

    def _invalidate_cache(self) -> None:
        with self._cache_lock:
            self._state_cache.clear()

    def state_json(self, branch_id=None) -> str:
        """带短 TTL 的状态 JSON 序列化缓存（写操作后主动失效）。"""
        key = branch_id or ""
        now = time.monotonic()
        with self._cache_lock:
            cached = self._state_cache.get(key)
            if cached is not None and now - cached[0] < self._state_ttl:
                return cached[1]
        text = json.dumps(self.state(branch_id), ensure_ascii=False, default=str)
        with self._cache_lock:
            if len(self._state_cache) > 32:
                self._state_cache.clear()
            self._state_cache[key] = (now, text)
        return text

    # ------------------------------------------------------------- shapes
    def _branch_brief(self, b: dict) -> dict:
        meta = b.get("meta") or {}
        return {
            "id": b["id"],
            "name": b["name"],
            "parent_id": b["parent_id"],
            "head_step_id": b["head_step_id"],
            "status": b["status"],
            "score": b["score"],
            "created_at": b["created_at"],
            "strategy": meta.get("strategy"),
            "task": meta.get("task"),
            "rubric": meta.get("rubric"),
            "steps": len(self.store.branch_chain(b["id"])),
        }

    def _pages_brief(self) -> list[dict]:
        return [
            {
                "id": p["id"],
                "kind": p["kind"],
                "title": p["title"],
                "tokens": p["tokens"],
                "importance": p["importance"],
                "access_count": p["access_count"],
                "origin_branch": p.get("origin_branch"),
                "pinned": bool(p.get("pinned")),
            }
            for p in self.store.list_pages(alive=True)
        ]

    def _global_stats(self) -> dict:
        counts = self.store.page_counts()
        branches = self.store.list_branches()
        return {
            "pages": sum(c["count"] for c in counts),
            "page_tokens": sum(c["tokens"] for c in counts),
            "by_kind": counts,
            "memories": sum(c["count"] for c in counts if c["kind"] == "memory"),
            "faults": self.store.count_events("page_fault"),
            "branches": len(branches),
            "tournaments": len(self.store.list_tournaments()),
        }

    def _branch_detail(self, branch_id: str) -> dict | None:
        branch = self.store.branch(branch_id)
        if branch is None:
            return None
        steps = []
        for s in self.store.branch_chain(branch_id):
            meta = s.get("meta") or {}
            steps.append(
                {
                    "id": s["id"],
                    "seq": s["seq"],
                    "type": s["type"],
                    "branch_id": s["branch_id"],
                    "own": s["branch_id"] == branch_id,
                    "content": s["content"],
                    "thought": meta.get("thought", ""),
                    "tool": meta.get("tool"),
                    "args": meta.get("args"),
                    "page_id": meta.get("page_id"),
                    "result_preview": meta.get("result_preview"),
                    "faults": meta.get("faults") or [],
                    "resident": meta.get("resident") or [],
                    "loaded": meta.get("loaded") or [],
                    "evicted": meta.get("evicted") or [],
                    "manifest": meta.get("manifest"),
                }
            )
        return {"branch": self._branch_brief(branch), "steps": steps, "chain_len": len(steps)}

    def _tournaments(self) -> list[dict]:
        out = []
        for t in self.store.list_tournaments():
            base = self.store.branch(t.get("base_branch")) if t.get("base_branch") else None
            out.append(
                {
                    "id": t["id"],
                    "task": t["task"],
                    "base_branch": t.get("base_branch"),
                    "base_branch_name": base["name"] if base else t.get("base_branch"),
                    "base_step_id": t.get("base_step_id"),
                    "created_at": t.get("created_at"),
                    "winner_branch": t.get("winner_branch"),
                    "candidates": t.get("candidates") or [],
                }
            )
        return out

    # -------------------------------------------------------------- reads
    def state(self, branch_id=None) -> dict:
        branches = self.store.list_branches()
        active = self.store.meta_get("active_branch")
        if branch_id:
            b = self.store.resolve_branch(branch_id)
            selected = b["id"] if b else None
        elif active and self.store.branch(active):
            selected = active
        else:
            selected = branches[-1]["id"] if branches else None
        return {
            "app": {"name": APP_NAME, "version": VERSION, "db": self.db_path},
            "active_branch": active,
            "selected_branch": selected,
            "stats": self._global_stats(),
            "branches": [self._branch_brief(b) for b in branches],
            "tournaments": self._tournaments(),
            "events": self.store.recent_events(36),
            "pages": self._pages_brief(),
            "selected": self._branch_detail(selected) if selected else None,
        }

    def page(self, page_id: int) -> dict | None:
        page = self.store.get_page(page_id)
        if page is None:
            return None
        page = dict(page)
        page.pop("hash", None)
        page["links"] = self.store.list_links(page["id"])
        return page

    # ------------------------------------------------------------ mutations
    def fork(self, payload: dict) -> dict:
        ref = payload.get("branch_id") or self.store.meta_get("active_branch") or "main"
        step_id = payload.get("step_id")
        name = (payload.get("name") or "").strip() or None
        branch = self.kernel.fork(
            ref, name=name, at_step_id=int(step_id) if step_id not in (None, "") else None
        )
        self._invalidate_cache()
        return self._branch_brief(branch)

    def rewind(self, payload: dict) -> dict:
        ref = payload.get("branch_id")
        step_id = payload.get("step_id")
        if ref is None or step_id in (None, ""):
            raise ValueError("rewind 需要 branch_id 与 step_id")
        branch = self.kernel.rewind(ref, int(step_id))
        self._invalidate_cache()
        return self._branch_brief(branch)

    def activate(self, payload: dict) -> dict:
        ref = payload.get("branch_id")
        branch = self.store.resolve_branch(ref) if ref else None
        if branch is None:
            raise KeyError(f"分支不存在: {ref}")
        self.store.meta_set("active_branch", branch["id"])
        self.store.log_event("activate", branch_id=branch["id"])
        self._invalidate_cache()
        return {"active_branch": branch["id"], "branch": self._branch_brief(branch)}

    def gc(self, payload: dict) -> dict:
        ref = payload.get("branch_id")
        branch = self.store.resolve_branch(ref) if ref else None
        result = consolidate(self.store, branch_id=branch["id"] if branch else None)
        self._invalidate_cache()
        return result

    def tournament(self, payload: dict) -> dict:
        ref = payload.get("branch_id") or self.store.meta_get("active_branch") or "main"
        base = self.store.resolve_branch(ref)
        if base is None:
            raise KeyError(f"分支不存在: {ref}")
        task = (payload.get("task") or "").strip() or DEMO_TASK
        try:
            budget = int(payload.get("budget") or self.kernel.budget)
        except (TypeError, ValueError):
            budget = self.kernel.budget
        rubric_fn = demo_rubric if SCHEME_RE.search(task) else generic_rubric
        with self._tournament_lock:
            tour = self.kernel.run_tournament(
                base["id"],
                task,
                ["breadth", "depth", "risk"],
                planner_factory=lambda strategy: ScriptedPlanner(strategy=strategy),
                rubric_fn=rubric_fn,
                budget=budget,
                adopt=True,
            )
        self._invalidate_cache()
        return {
            "id": tour["id"],
            "task": tour["task"],
            "winner": tour["winner"]["branch_name"],
            "winner_branch": tour["winner"]["branch_id"],
            "scores": {c["branch_name"]: c["score"] for c in tour["candidates"]},
            "candidates": [
                {
                    "branch_id": c["branch_id"],
                    "branch_name": c["branch_name"],
                    "strategy": c["strategy"],
                    "score": c["score"],
                }
                for c in tour["candidates"]
            ],
        }


# ------------------------------------------------------------------ HTTP
def make_handler(app: DashboardApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MindVM/" + VERSION

        def log_message(self, fmt, *args):  # 安静模式
            return

        def _send(self, body: bytes, content_type: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200):
            self._send(
                json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                "application/json; charset=utf-8",
                status,
            )

        def _html(self, text: str, status: int = 200):
            self._send(text.encode("utf-8"), "text/html; charset=utf-8", status)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                index = WEB_DIR / "index.html"
                if not index.exists():
                    self._html("<h1>MindVM</h1><p>缺少 web/index.html</p>", 500)
                    return
                self._html(index.read_text(encoding="utf-8"))
                return
            if path == "/api/state":
                branch = (qs.get("branch") or [None])[0]
                self._send(app.state_json(branch).encode("utf-8"), "application/json; charset=utf-8")
                return
            if path.startswith("/api/page/"):
                try:
                    pid = int(path.rsplit("/", 1)[1])
                except ValueError:
                    self._json({"ok": False, "error": "bad page id"}, 400)
                    return
                page = app.page(pid)
                if page is None:
                    self._json({"ok": False, "error": "page not found"}, 404)
                else:
                    self._json({"ok": True, "page": page})
                return
            if path == "/api/diff":
                a = (qs.get("a") or [""])[0]
                b = (qs.get("b") or [""])[0]
                try:
                    self._json({"ok": True, "diff": app.kernel.diff_branches(a, b)})
                except Exception as exc:  # noqa: BLE001
                    self._json({"ok": False, "error": str(exc)}, 400)
                return
            self._json({"ok": False, "error": "not found"}, 404)

        def do_POST(self):
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                payload = {}
            try:
                if parsed.path == "/api/fork":
                    self._json({"ok": True, "branch": app.fork(payload)})
                elif parsed.path == "/api/rewind":
                    self._json({"ok": True, "branch": app.rewind(payload)})
                elif parsed.path == "/api/activate":
                    self._json({"ok": True, **app.activate(payload)})
                elif parsed.path == "/api/gc":
                    self._json({"ok": True, "gc": app.gc(payload)})
                elif parsed.path == "/api/tournament":
                    self._json({"ok": True, "tournament": app.tournament(payload)})
                else:
                    self._json({"ok": False, "error": "not found"}, 404)
            except Exception as exc:  # noqa: BLE001
                self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 400)

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def create_server(app: DashboardApp, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> _Server:
    return _Server((host, int(port)), make_handler(app))


def serve(db_path=DEMO_DB, port: int = DEFAULT_PORT, open_browser: bool = True, host: str = "127.0.0.1"):
    app = DashboardApp(db_path)
    httpd = create_server(app, host=host, port=port)
    real_host, real_port = httpd.server_address[0], httpd.server_address[1]
    url = f"http://{real_host}:{real_port}/"
    print(f"MindVM Dashboard 已启动：{url}")
    print("按 Ctrl+C 停止。")
    if open_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止 Dashboard。")
    finally:
        httpd.server_close()
    return url
