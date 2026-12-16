"""MCP 风格 JSON-RPC 2.0 over stdio 服务端：把 MindVM 的页面池、记忆与分支能力暴露给任意 Agent。"""

from __future__ import annotations

import json
import sys

from .config import VERSION
from .demo import ingest_corpus
from .kernel import Kernel
from .memory import consolidate
from .store import Store

TOOLS = [
    {
        "name": "mindvm_search",
        "description": "检索 MindVM 页面池（语料、技能、记忆），返回页面编号、标题与摘要，不把全文塞进调用方上下文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词"},
                "k": {"type": "integer", "default": 5},
                "branch": {"type": "string", "description": "分支名或 id（默认活动分支）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "mindvm_open",
        "description": "按页面编号读取页面全文，并累计访问次数。",
        "inputSchema": {
            "type": "object",
            "properties": {"page_id": {"type": "integer"}},
            "required": ["page_id"],
        },
    },
    {
        "name": "mindvm_remember",
        "description": "把一条事实写入长期记忆（kind=memory，按分支谱系隔离）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string"},
                "importance": {"type": "number", "default": 0.7},
                "branch": {"type": "string"},
            },
            "required": ["title", "content"],
        },
    },
    {
        "name": "mindvm_recall",
        "description": "在可见的长期记忆中检索。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "k": {"type": "integer", "default": 5},
                "branch": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "mindvm_stats",
        "description": "查看页面池、分支与活动分支的上下文虚拟内存统计。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mindvm_branches",
        "description": "列出所有分支及其状态、得分与步数。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mindvm_fork",
        "description": "从指定分支的某个步骤写时复制分叉出新分支。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "branch": {"type": "string"},
                "at_step_id": {"type": "integer"},
                "name": {"type": "string"},
            },
        },
    },
    {
        "name": "mindvm_rewind",
        "description": "把分支头指针回退到其历史上的某个步骤。",
        "inputSchema": {
            "type": "object",
            "properties": {"branch": {"type": "string"}, "step_id": {"type": "integer"}},
            "required": ["branch", "step_id"],
        },
    },
    {
        "name": "mindvm_diff",
        "description": "对比两条分支的步骤、页面与最终答复差异。",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "required": ["a", "b"],
        },
    },
    {
        "name": "mindvm_gc",
        "description": "整理长期记忆：合并近似重复项，晋升高频记忆。",
        "inputSchema": {"type": "object", "properties": {"branch": {"type": "string"}}},
    },
    {
        "name": "mindvm_skill_list",
        "description": "列出 skills/ 目录下可用技能。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mindvm_skill_invoke",
        "description": "在隔离子进程中执行技能，例如 calc 技能：{\"name\":\"calc\",\"args\":{\"expr\":\"14.8 / 4.0\"}}。",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "args": {"type": "object"}},
            "required": ["name"],
        },
    },
]


class McpServer:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        self.store = Store(self.db_path)
        self.kernel = Kernel(self.store)
        self.kernel.sync_skills()
        ingest_corpus(self.store)

    # ------------------------------------------------------------- helpers
    def _branch(self, ref=None) -> dict:
        if ref:
            branch = self.store.resolve_branch(ref)
            if branch is None:
                raise KeyError(f"分支不存在: {ref}")
            return branch
        active = self.store.meta_get("active_branch")
        branch = self.store.resolve_branch(active) if active else None
        return branch or self.store.ensure_branch("main")

    @staticmethod
    def _brief(branch: dict) -> dict:
        meta = branch.get("meta") or {}
        return {
            "id": branch["id"],
            "name": branch["name"],
            "parent_id": branch["parent_id"],
            "status": branch["status"],
            "score": branch["score"],
            "strategy": meta.get("strategy"),
            "head_step_id": branch["head_step_id"],
        }

    @staticmethod
    def _tool_result(payload, is_error: bool = False) -> dict:
        return {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
            "isError": is_error,
        }

    # --------------------------------------------------------------- tools
    def call_tool(self, name: str, arguments: dict) -> dict:
        arguments = arguments or {}
        try:
            if name == "mindvm_search":
                branch = self._branch(arguments.get("branch"))
                hits = self.kernel.search(
                    str(arguments.get("query", "")),
                    k=int(arguments.get("k", 5)),
                    branch_id=branch["id"],
                )
                return self._tool_result({"branch": branch["name"], "hits": hits})

            if name == "mindvm_open":
                page = self.store.get_page(int(arguments.get("page_id")))
                if page is None or not page["alive"]:
                    return self._tool_result({"ok": False, "error": "page not found"}, is_error=True)
                self.store.touch_page(page["id"])
                return self._tool_result(
                    {
                        "ok": True,
                        "page": {
                            k: page[k]
                            for k in ("id", "kind", "title", "content", "tokens", "importance", "origin_branch")
                        },
                    }
                )

            if name == "mindvm_remember":
                branch = self._branch(arguments.get("branch"))
                title = str(arguments.get("title") or "记忆片段")
                content = str(arguments.get("content") or "")
                if not content.strip():
                    return self._tool_result({"ok": False, "error": "content 不能为空"}, is_error=True)
                try:
                    importance = float(arguments.get("importance", 0.7))
                except (TypeError, ValueError):
                    importance = 0.7
                res = self.store.add_page(
                    "memory",
                    title,
                    content,
                    importance=min(1.0, max(0.0, importance)),
                    origin_branch=branch["id"],
                    meta={"type": "mcp_memory"},
                )
                self.store.log_event(
                    "memory_add", branch_id=branch["id"], page_id=res["id"], title=title, dedup=not res["created"]
                )
                return self._tool_result({"ok": True, "id": res["id"], "title": title, "created": res["created"]})

            if name == "mindvm_recall":
                branch = self._branch(arguments.get("branch"))
                hits = self.kernel.search(
                    str(arguments.get("query", "")),
                    k=int(arguments.get("k", 5)),
                    branch_id=branch["id"],
                    kinds=("memory",),
                )
                return self._tool_result({"branch": branch["name"], "hits": hits})

            if name == "mindvm_stats":
                counts = self.store.page_counts()
                active = self.store.meta_get("active_branch")
                branch = self._branch()
                return self._tool_result(
                    {
                        "pages": sum(c["count"] for c in counts),
                        "page_tokens": sum(c["tokens"] for c in counts),
                        "by_kind": counts,
                        "active_branch": active,
                        "default_branch": self._brief(branch),
                        "branches": len(self.store.list_branches()),
                        "faults": self.store.count_events("page_fault"),
                    }
                )

            if name == "mindvm_branches":
                return self._tool_result({"branches": [self._brief(b) for b in self.store.list_branches()]})

            if name == "mindvm_fork":
                parent = self._branch(arguments.get("branch"))
                at_step = arguments.get("at_step_id")
                branch = self.kernel.fork(
                    parent["id"],
                    name=(arguments.get("name") or "").strip() or None,
                    at_step_id=int(at_step) if at_step not in (None, "") else None,
                )
                return self._tool_result({"ok": True, "branch": self._brief(branch)})

            if name == "mindvm_rewind":
                branch = self.kernel.rewind(arguments.get("branch"), int(arguments.get("step_id")))
                return self._tool_result({"ok": True, "branch": self._brief(branch)})

            if name == "mindvm_diff":
                d = self.kernel.diff_branches(arguments.get("a"), arguments.get("b"))
                d = dict(d)
                if isinstance(d.get("final_a"), str):
                    d["final_a"] = d["final_a"][:400]
                if isinstance(d.get("final_b"), str):
                    d["final_b"] = d["final_b"][:400]
                return self._tool_result(d)

            if name == "mindvm_gc":
                branch = self._branch(arguments.get("branch")) if arguments.get("branch") else None
                res = consolidate(self.store, branch_id=branch["id"] if branch else None)
                return self._tool_result(res)

            if name == "mindvm_skill_list":
                return self._tool_result(
                    {
                        "skills": [
                            {"name": sk.name, "description": sk.description, "triggers": sk.triggers}
                            for sk in self.kernel.skills.list()
                        ]
                    }
                )

            if name == "mindvm_skill_invoke":
                skill_name = str(arguments.get("name") or "")
                args = arguments.get("args") if isinstance(arguments.get("args"), dict) else {}
                if self.kernel.skills.get(skill_name) is None:
                    return self._tool_result({"ok": False, "error": f"未知技能: {skill_name}"}, is_error=True)
                self.store.log_event("skill_call", skill=skill_name)
                return self._tool_result(self.kernel.skills.invoke(skill_name, args))

            return self._tool_result({"ok": False, "error": f"未知工具: {name}"}, is_error=True)
        except Exception as exc:  # noqa: BLE001
            return self._tool_result({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, is_error=True)

    # -------------------------------------------------------------- JSON-RPC
    def handle(self, request):
        if not isinstance(request, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        rid = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}
        if rid is None and isinstance(method, str) and method.startswith("notifications/"):
            return None
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "mindvm", "version": VERSION},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            result = self.call_tool(str(params.get("name") or ""), params.get("arguments") or {})
        else:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve_stdio(db_path) -> None:
    """从 stdin 逐行读取 JSON-RPC 请求，向 stdout 逐行写出响应。"""
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    server = McpServer(db_path)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
        else:
            response = server.handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False, default=str) + "\n")
            sys.stdout.flush()
