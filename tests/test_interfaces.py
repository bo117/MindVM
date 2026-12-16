"""接口层测试：模型动作解析 / CommandPlanner、Dashboard HTTP、MCP stdio 服务、CLI。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mindvm.dashboard import DashboardApp, create_server  # noqa: E402
from mindvm.demo import run_demo  # noqa: E402
from mindvm.model import CommandPlanner, parse_action  # noqa: E402


class InterfacesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = ROOT / ".tmp"
        base.mkdir(exist_ok=True)
        cls.tmp = Path(tempfile.mkdtemp(prefix="iface_", dir=str(base)))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # --------------------------------------------------------------- model
    def test_parse_action(self):
        action = parse_action('```json\n{"thought":"t","tool":"ctx.open","args":{"page_id":3}}\n```')
        self.assertEqual(action["tool"], "ctx.open")
        self.assertEqual(action["args"]["page_id"], 3)
        embedded = parse_action('blah {"thought":"x","final":"done"} trailing')
        self.assertEqual(embedded["final"], "done")
        self.assertIsNone(parse_action("just plain text"))

    def test_command_planner(self):
        script = (
            "import sys; sys.stdin.read(); "
            "print('{\"thought\":\"来自外部命令\",\"final\":\"done\"}')"
        )
        planner = CommandPlanner([sys.executable, "-c", script])
        ctx = SimpleNamespace(rendered_context="[系统]\n测试上下文", tools={"ctx.search": "描述"})
        action = planner.next_action(ctx)
        self.assertEqual(action["final"], "done")
        self.assertIn("外部命令", action["thought"])

    # ----------------------------------------------------------- dashboard
    def test_dashboard_http(self):
        db = self.tmp / "dash.db"
        run_demo(db_path=db, budget=720, fresh=True)
        app = DashboardApp(db)
        httpd = create_server(app, port=0)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(base + "/", timeout=5) as resp:
                html = resp.read().decode("utf-8")
            self.assertIn("MindVM", html)
            self.assertIn("/api/state", html)

            with urllib.request.urlopen(base + "/api/state", timeout=5) as resp:
                state = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(state["app"]["name"], "MindVM")
            self.assertGreaterEqual(len(state["branches"]), 4)
            self.assertGreaterEqual(len(state["tournaments"]), 1)
            self.assertTrue(state["selected"]["steps"])
            last = state["selected"]["steps"][-1]
            self.assertLessEqual(last["manifest"]["used_tokens"], last["manifest"]["budget"])
            self.assertGreaterEqual(state["stats"]["faults"], 1)

            pid = state["pages"][0]["id"]
            with urllib.request.urlopen(base + f"/api/page/{pid}", timeout=5) as resp:
                page = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(page["ok"])
            self.assertIn("content", page["page"])

            target_branch = state["branches"][0]["id"]
            req = urllib.request.Request(
                base + "/api/activate",
                data=json.dumps({"branch_id": target_branch}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                activated = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(activated["ok"])
            self.assertEqual(activated["active_branch"], target_branch)

            req = urllib.request.Request(
                base + "/api/gc",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                gc = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(gc["ok"])
            self.assertIn("scanned", gc["gc"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    # ----------------------------------------------------------------- mcp
    def test_mcp_stdio(self):
        db = self.tmp / "mcp.db"
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "mindvm_search", "arguments": {"query": "微电网 成本"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "mindvm_skill_invoke", "arguments": {"name": "calc", "args": {"expr": "14.8 / 4.0"}}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "mindvm_remember", "arguments": {"title": "测试记忆", "content": "MCP 写入的一条事实"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "mindvm_nope", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "no/such"},
        ]
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "start.py"), "mcp", "--db", str(db)],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[:400])
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        by_id = {d.get("id"): d for d in lines}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "mindvm")
        self.assertEqual(len(by_id[2]["result"]["tools"]), 12)

        hits = json.loads(by_id[3]["result"]["content"][0]["text"])["hits"]
        self.assertTrue(hits)
        self.assertIn("微电网", hits[0]["title"])

        calc = json.loads(by_id[4]["result"]["content"][0]["text"])
        self.assertTrue(calc["ok"])
        self.assertEqual(calc["result"], "3.7")

        remembered = json.loads(by_id[5]["result"]["content"][0]["text"])
        self.assertTrue(remembered["ok"])
        self.assertTrue(remembered["created"])

        self.assertTrue(by_id[6]["result"]["isError"])
        self.assertEqual(by_id[7]["error"]["code"], -32601)

    # ----------------------------------------------------------------- cli
    def test_cli_demo_and_stats(self):
        db = self.tmp / "cli.db"
        env = {"PYTHONIOENCODING": "utf-8", "NO_COLOR": "1", "PATH": str(Path(sys.executable).parent), "SYSTEMROOT": "C:\\Windows"}
        proc = subprocess.run(
            [sys.executable, str(ROOT / "start.py"), "demo", "--db", str(db)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[:500])
        self.assertIn("锦标赛评分", proc.stdout)
        self.assertIn("上下文虚拟内存统计", proc.stdout)
        self.assertIn("推荐", proc.stdout)

        proc2 = subprocess.run(
            [sys.executable, str(ROOT / "start.py"), "stats", "--db", str(db)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            env=env,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr[:300])
        self.assertIn("活动分支", proc2.stdout)
        self.assertIn("main~breadth", proc2.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
