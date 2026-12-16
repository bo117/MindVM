"""可插拔的规划器/模型后端：离线脚本规划器（默认）、外部命令、OpenAI 兼容接口。"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import urllib.request


def parse_action(text: str) -> dict | None:
    """解析模型输出：优先解析 JSON 动作，失败返回 None（调用方按纯文本兜底）。"""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    obj = None
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        i, j = t.find("{"), t.rfind("}")
        if i != -1 and j > i:
            try:
                obj = json.loads(t[i : j + 1])
            except json.JSONDecodeError:
                obj = None
    if not isinstance(obj, dict):
        return None
    action: dict = {"thought": str(obj.get("thought", ""))}
    if obj.get("final"):
        action["final"] = str(obj["final"])
    if obj.get("tool"):
        action["tool"] = str(obj["tool"])
        args = obj.get("args")
        action["args"] = args if isinstance(args, dict) else {}
    return action


def instruction_prompt(ctx) -> str:
    """构造给外部模型/命令的指令文本，要求输出 JSON 动作。"""
    tool_names = ", ".join(sorted(getattr(ctx, "tools", {}) or {}))
    return (
        "你是运行在 MindVM 中的智能体。你只能看到下面渲染出的常驻上下文页面。\n"
        "请输出且仅输出一个 JSON 对象：\n"
        '  调用工具：{"thought":"...","tool":"工具名","args":{...}}\n'
        '  直接回答：{"thought":"...","final":"最终答复"}\n'
        f"可用工具: {tool_names}\n"
        "引用页面内容时请写 [p页面编号]；需要未常驻页面的内容时调用 ctx.open(page_id)。\n\n"
        + getattr(ctx, "rendered_context", "")
    )


class CommandPlanner:
    """把指令文本通过 stdin 交给任意外部命令，读取 stdout 作为动作 JSON。
    适合包装本地模型 CLI（如 ollama / llamafile / 自写脚本）。
    """

    def __init__(self, cmd):
        self.cmd = cmd if isinstance(cmd, list) else shlex.split(cmd)
        if not self.cmd:
            raise ValueError("CommandPlanner 需要一个外部命令")

    def next_action(self, ctx) -> dict:
        prompt = instruction_prompt(ctx)
        try:
            proc = subprocess.run(
                self.cmd,
                input=prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
        except Exception as exc:  # noqa: BLE001
            return {"thought": f"命令模型调用失败: {exc}", "final": f"模型后端不可用：{exc}"}
        out = (proc.stdout or "").strip()
        action = parse_action(out)
        if action is not None:
            return action
        fallback = out or (proc.stderr or "").strip()[:500] or "(模型返回空响应)"
        return {"thought": "模型返回纯文本，直接作为最终答复。", "final": fallback}


class OpenAICompatPlanner:
    """OpenAI 兼容 /chat/completions 接口。通过环境变量配置：
    MINDVM_BASE_URL / MINDVM_API_KEY / MINDVM_MODEL
    """

    def __init__(self, base_url=None, api_key=None, model=None, timeout: float = 90.0):
        self.base_url = (
            base_url or os.environ.get("MINDVM_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self.api_key = api_key or os.environ.get("MINDVM_API_KEY") or ""
        self.model = model or os.environ.get("MINDVM_MODEL") or "gpt-4o-mini"
        self.timeout = timeout

    def next_action(self, ctx) -> dict:
        prompt = instruction_prompt(ctx)
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001
            return {"thought": f"远端模型调用失败: {exc}", "final": f"远端模型不可用：{exc}"}
        action = parse_action(text)
        if action is not None:
            return action
        return {"thought": "模型返回纯文本，直接作为最终答复。", "final": text}


def build_planner(kind: str = "mock", strategy: str = "breadth", cmd: str | None = None):
    """根据命令行参数构造规划器。"""
    kind = (kind or "mock").lower()
    if kind == "cmd":
        command = cmd or os.environ.get("MINDVM_MODEL_CMD", "")
        if not command:
            raise ValueError("使用 --planner cmd 需要 --cmd 或环境变量 MINDVM_MODEL_CMD")
        return CommandPlanner(command)
    if kind == "openai":
        return OpenAICompatPlanner()
    from .planner import ScriptedPlanner

    return ScriptedPlanner(strategy=strategy)
