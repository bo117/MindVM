"""文件夹化 Agent 技能：SKILL.md 声明元数据，run.py 以子进程隔离执行。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    meta: dict = {}
    body_start = len(lines)
    for i in range(1, len(lines)):
        line = lines[i].strip()
        if line == "---":
            body_start = i + 1
            break
        if ":" in line:
            key, val = line.split(":", 1)
            key = key.strip()
            val = val.strip()
            if val.startswith("[") and val.endswith("]"):
                meta[key] = [x.strip().strip("'\"") for x in val[1:-1].split(",") if x.strip()]
            else:
                meta[key] = val.strip("'\"")
    body = "\n".join(lines[body_start:]).strip()
    return meta, body


@dataclass
class Skill:
    name: str
    description: str
    triggers: list[str]
    body: str
    full_text: str
    folder: str
    run_py: str | None = None
    timeout: float = 8.0


class SkillRegistry:
    """扫描 skills/*/SKILL.md，按名称注册并可在隔离子进程中调用。"""

    def __init__(self, skills_dir):
        self.skills_dir = Path(skills_dir)
        self._skills: dict[str, Skill] = {}
        self.load()

    def load(self) -> list[Skill]:
        self._skills = {}
        if not self.skills_dir.exists():
            return []
        for skill_md in sorted(self.skills_dir.glob("*/SKILL.md")):
            try:
                text = skill_md.read_text(encoding="utf-8")
            except OSError:
                continue
            meta, body = _parse_frontmatter(text)
            folder = skill_md.parent
            run_py = folder / "run.py"
            name = str(meta.get("name") or folder.name)
            triggers = meta.get("triggers") or []
            if isinstance(triggers, str):
                triggers = [triggers]
            try:
                timeout = float(meta.get("timeout", 8.0))
            except (TypeError, ValueError):
                timeout = 8.0
            self._skills[name] = Skill(
                name=name,
                description=str(meta.get("description", "")),
                triggers=list(triggers),
                body=body,
                full_text=text.strip(),
                folder=str(folder),
                run_py=str(run_py) if run_py.exists() else None,
                timeout=timeout,
            )
        return self.list()

    def list(self) -> list[Skill]:
        return [self._skills[k] for k in sorted(self._skills)]

    def get(self, name: str) -> Skill | None:
        return self._skills.get(name)

    def invoke(self, name: str, args: dict | None = None) -> dict:
        skill = self.get(name)
        if skill is None:
            return {"ok": False, "skill": name, "error": f"unknown skill: {name}"}
        if not skill.run_py:
            return {"ok": False, "skill": name, "error": "skill has no run.py"}
        payload = dict(args or {})
        try:
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-I", skill.run_py],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=skill.timeout,
                cwd=skill.folder,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "skill": name, "error": f"timeout after {skill.timeout}s"}
        except OSError as exc:
            return {"ok": False, "skill": name, "error": f"spawn failed: {exc}"}
        out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            detail = (proc.stderr or out or "").strip()[:200]
            return {"ok": False, "skill": name, "error": f"exit {proc.returncode}: {detail}"}
        try:
            data = json.loads(out.splitlines()[-1]) if out else {}
        except json.JSONDecodeError:
            return {"ok": False, "skill": name, "error": f"invalid output: {out[:120]}"}
        result = {"ok": bool(data.get("ok", True)), "skill": name}
        if "result" in data:
            result["result"] = data["result"]
        if data.get("error"):
            result["error"] = data["error"]
        return result


def sync_skill_pages(store, registry: SkillRegistry) -> dict[str, int]:
    """把每个技能的 SKILL.md 同步成 kind=skill 的全局页面，返回 name -> page_id。"""
    mapping: dict[str, int] = {}
    for skill in registry.list():
        res = store.add_page(
            "skill",
            f"技能 · {skill.name}",
            skill.full_text,
            importance=0.55,
            meta={"skill": skill.name, "description": skill.description, "triggers": skill.triggers},
        )
        mapping[skill.name] = res["id"]
    return mapping
