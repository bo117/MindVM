"""离线确定性规划器：用规则状态机驱动"检索 → 打开 → 计算 → 记忆 → 作答"。
三个策略（breadth / depth / risk）用于锦标赛中制造不同的推演轨迹；不依赖任何远端模型。
"""

from __future__ import annotations

import json
import re
from collections import deque

SCHEME_RE = re.compile(r"『([^』]+)』")


def parse_scheme(text: str) -> str | None:
    m = re.search(r"方案[：:]\s*([^\s，。；、]+)", text)
    return m.group(1) if m else None


def parse_num(text: str, label: str, unit: str):
    m = re.search(label + r"[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*" + unit, text)
    return float(m.group(1)) if m else None


def parse_field(text: str, label: str):
    m = re.search(label + r"[：:]\s*([^\n]+)", text)
    return m.group(1).strip() if m else None


class ScriptedPlanner:
    """离线规划器：根据 strategy 生成不同的检索计划并产出结构化答复。"""

    def __init__(self, strategy: str = "breadth"):
        self.strategy = strategy
        self.schemes: list[str] = []
        self.facts: dict[str, dict] = {}
        self.budget_info: dict = {}
        self.queue: deque = deque()
        self.initialized = False
        self.generic = False
        self.skill_loaded = False
        self.phase_memories = False
        self.remembered: set[str] = set()
        self.opened: set[int] = set()
        self.generic_docs: list[dict] = []

    # -------------------------------------------------------------- results
    def _process(self, last: dict) -> None:
        tool = last.get("tool")
        args = last.get("args") or {}
        content = last.get("content") or ""
        data = last.get("data") or {}

        if tool == "ctx.search":
            try:
                payload = json.loads(content)
            except (json.JSONDecodeError, TypeError):
                payload = {}
            docs = [h for h in (payload.get("hits") or []) if h.get("kind") == "doc"]
            if self.generic:
                if not self.generic_docs and not self.queue:
                    for hit in docs[:2]:
                        self.queue.appendleft({"kind": "open", "id": hit["id"]})
                return
            chosen = None
            for hit in docs:
                if hit.get("id") not in self.opened:
                    chosen = hit
                    break
            if chosen is not None:
                self.queue.appendleft({"kind": "open", "id": chosen["id"]})

        elif tool == "ctx.open":
            pid = data.get("page_id")
            if pid is None:
                return
            self.opened.add(int(pid))
            title = data.get("title") or f"p{pid}"
            if self.generic:
                self.generic_docs.append({"id": int(pid), "title": title, "text": content})
                return
            if "年度可投资金" in content:
                self._parse_budget(content, int(pid))
            scheme = parse_scheme(content)
            if not scheme:
                return
            f = self.facts.setdefault(scheme, {"sources": []})
            inv = parse_num(content, "投资额", "亿元")
            ben = parse_num(content, "年化净收益", "亿元")
            carbon = parse_num(content, "减碳量", "万吨")
            risk = parse_field(content, "风险等级")
            if risk and risk[:1] in ("低", "中", "高"):
                f["风险等级"] = risk[:1]
            if inv is not None:
                f["投资额"] = inv
            if ben is not None:
                f["年化净收益"] = ben
            if carbon is not None:
                f["减碳量"] = carbon
            period = parse_field(content, "建设周期")
            if period:
                f["建设周期"] = period
            for label, key in (("要点", "要点"), ("主要风险", "主要风险"), ("缓解措施", "缓解措施")):
                val = parse_field(content, label)
                if val:
                    f[key] = val
            if "落地进度" in title and "进展" not in f:
                for line in content.splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "方案：" not in line and "实施主体" not in line:
                        f["进展"] = line
                        break
            if int(pid) not in f["sources"]:
                f["sources"].append(int(pid))
            if inv is not None and ben is not None and "回收期" not in f:
                self.queue.appendleft({"kind": "calc", "scheme": scheme})

        elif tool == "skill.read":
            if data.get("skill") == "calc":
                self.skill_loaded = True

        elif tool == "skill.invoke":
            scheme = args.get("scheme")
            try:
                payload = json.loads(content)
            except (json.JSONDecodeError, TypeError):
                payload = {}
            if scheme and payload.get("ok") and payload.get("result") is not None:
                self.facts.setdefault(scheme, {"sources": []})["回收期"] = str(payload["result"])

    def _parse_budget(self, content: str, pid: int) -> None:
        m = re.search(r"年度可投资金[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*亿元", content)
        if m:
            self.budget_info["fund"] = m.group(1)
        self.budget_info["source"] = pid

    # ----------------------------------------------------------------- queue
    def _init_queue(self, task: str) -> None:
        self.initialized = True
        self.schemes = SCHEME_RE.findall(task)
        if not self.schemes:
            self.generic = True
            self.queue.append({"kind": "search", "query": task.strip().replace("\n", " ")[:60]})
            return
        s = self.schemes
        if self.strategy == "depth":
            s0 = s[0]
            s1 = s[1] if len(s) > 1 else s[0]
            queries = [
                f"{s0} 成本 效益",
                f"{s0} 风险",
                f"{s0} 落地进度",
                f"{s1} 成本 效益",
                "预算 评审标准",
            ]
        elif self.strategy == "risk":
            queries = (
                [f"{x} 风险" for x in s]
                + [f"{x} 成本 效益" for x in s[1:]]
                + ["预算 评审标准"]
            )
        else:
            queries = [f"{x} 成本 效益" for x in s] + [f"{x} 风险" for x in s] + ["预算 评审标准"]
        for q in queries:
            self.queue.append({"kind": "search", "query": q})

    # ---------------------------------------------------------------- action
    def next_action(self, ctx) -> dict:
        if ctx.last_result is not None:
            self._process(ctx.last_result)
        if not self.initialized:
            self._init_queue(ctx.task)

        while True:
            if not self.queue:
                if not self.phase_memories:
                    self.phase_memories = True
                    if not self.generic:
                        for scheme in self.schemes:
                            f = self.facts.get(scheme) or {}
                            if "回收期" in f and scheme not in self.remembered:
                                self.queue.append({"kind": "remember", "scheme": scheme})
                        if self.facts:
                            self.queue.append({"kind": "recall"})
                if not self.queue:
                    return {"thought": "资料已足够，撰写最终答复。", "final": self._compose()}

            intent = self.queue.popleft()
            kind = intent["kind"]

            if kind == "search":
                return {
                    "thought": f"检索语料：{intent['query']}",
                    "tool": "ctx.search",
                    "args": {"query": intent["query"], "k": 4},
                }

            if kind == "open":
                return {
                    "thought": f"打开命中的资料页 p{intent['id']} 核对细节。",
                    "tool": "ctx.open",
                    "args": {"page_id": intent["id"]},
                }

            if kind == "calc":
                scheme = intent["scheme"]
                f = self.facts.get(scheme, {})
                if not self.skill_loaded:
                    self.queue.appendleft(intent)
                    return {
                        "thought": "计算前先读取 calc 技能说明（加载程序性记忆）。",
                        "tool": "skill.read",
                        "args": {"name": "calc"},
                    }
                inv = f.get("投资额")
                ben = f.get("年化净收益")
                if inv is None or not ben:
                    continue
                return {
                    "thought": f"调用 calc 计算「{scheme}」的回收期：{inv:g} / {ben:g}。",
                    "tool": "skill.invoke",
                    "args": {"name": "calc", "expr": f"{inv} / {ben}", "scheme": scheme},
                }

            if kind == "remember":
                scheme = intent["scheme"]
                f = self.facts.get(scheme, {})
                title, content = self._fact_page(scheme, f)
                self.remembered.add(scheme)
                return {
                    "thought": f"把「{scheme}」的关键指标写入长期记忆，便于复述与引用。",
                    "tool": "ctx.remember",
                    "args": {"title": title, "content": content, "importance": 0.8},
                }

            if kind == "recall":
                return {
                    "thought": "回忆已写入记忆的方案要点，核对是否有遗漏。",
                    "tool": "ctx.recall",
                    "args": {"query": "方案 回收期 风险 预算", "k": 5},
                }

            return {"thought": "完成。", "final": self._compose()}

    # ----------------------------------------------------------- fact memory
    def _fact_page(self, scheme: str, f: dict) -> tuple[str, str]:
        lines = [f"方案：{scheme}"]
        if "投资额" in f:
            lines.append(f"投资额：{f['投资额']:g} 亿元")
        if "年化净收益" in f:
            lines.append(f"年化净收益：{f['年化净收益']:g} 亿元")
        if "回收期" in f:
            lines.append(f"回收期：{f['回收期']} 年（calc 计算）")
        if "减碳量" in f:
            lines.append(f"减碳量：{f['减碳量']:g} 万吨")
        if "风险等级" in f:
            lines.append(f"风险等级：{f['风险等级']}")
        if "要点" in f:
            lines.append(f"要点：{f['要点']}")
        if "主要风险" in f:
            lines.append(f"主要风险：{f['主要风险']}")
        if "缓解措施" in f:
            lines.append(f"缓解措施：{f['缓解措施']}")
        if f.get("sources"):
            lines.append("来源：" + "".join(f"[p{x}]" for x in f["sources"]))
        return f"{scheme} · 关键指标", "\n".join(lines)

    # ---------------------------------------------------------------- compose
    def _compose(self) -> str:
        if self.generic:
            return self._compose_generic()
        if self.strategy == "depth":
            return self._compose_depth()
        if self.strategy == "risk":
            return self._compose_risk()
        return self._compose_breadth()

    def _compose_generic(self) -> str:
        if not self.generic_docs:
            return "# 简要回答\n\n没有检索到可直接引用的资料。"
        lines = ["# 简要回答", "", "基于常驻上下文中的资料页面，整理要点如下：", ""]
        for doc in self.generic_docs:
            snippet = re.sub(r"\s+", " ", doc["text"]).strip()
            if len(snippet) > 160:
                snippet = snippet[:160] + "…"
            lines.append(f"- {doc['title']}：{snippet} [p{doc['id']}]")
        lines += ["", "以上内容来自本地语料检索，如需更完整结论可补充更具体的任务描述。"]
        return "\n".join(lines)

    def _cite(self, scheme: str) -> str:
        return "".join(f"[p{x}]" for x in (self.facts.get(scheme, {}).get("sources") or []))

    def _compose_breadth(self) -> str:
        s = self.schemes
        fund = float(self.budget_info.get("fund") or 15)
        budget_pid = self.budget_info.get("source")

        def val(scheme, key, fmt=None, default="—"):
            f = self.facts.get(scheme, {})
            if key not in f:
                return default
            v = f[key]
            return fmt.format(v) if fmt else str(v)

        dim = []
        best = None
        for scheme in s:
            f = self.facts.get(scheme, {})
            inv = f.get("投资额")
            pb = float(f["回收期"]) if "回收期" in f else None
            carbon = f.get("减碳量")
            risk = f.get("风险等级")
            eligible = (
                inv is not None
                and pb is not None
                and carbon is not None
                and risk is not None
                and inv <= fund
                and pb <= 5.0
                and risk in ("低", "中")
                and carbon >= 5.0
            )
            dim.append((scheme, eligible, pb))
            if eligible and (best is None or pb < best[1]):
                best = (scheme, pb)
        rec = best[0] if best else (s[0] if s else "—")

        lines = ["# 晨湾市 2027 年城市韧性方案投资建议", "", "## 结论"]
        if best:
            rf = self.facts.get(rec, {})
            srcs = "".join(f"[p{x}]" for x in rf.get("sources", [])[:2])
            if budget_pid:
                srcs += f"[p{budget_pid}]"
            lines.append(
                f"建议优先投资「{rec}」方案：回收期约 {rf.get('回收期', '—')} 年，为入围方案中最短；"
                f"投资额 {rf.get('投资额', 0):g} 亿元未超过年度可投资金 {self.budget_info.get('fund', '15')} 亿元；"
                f"年减碳量 {rf.get('减碳量', 0):g} 万吨，满足不低于 5 万吨的门槛；"
                f"风险等级为{rf.get('风险等级', '—')}，符合风险等级不高于中的要求。{srcs}"
            )
        else:
            lines.append("在现有资料下，没有方案同时满足全部评审约束，建议补充资料后再决策。")

        lines += [
            "",
            "## 指标对比",
            "| 方案 | 投资额（亿元） | 年化净收益（亿元） | 回收期（年） | 减碳量（万吨/年） | 风险等级 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for scheme in s:
            f = self.facts.get(scheme, {})
            lines.append(
                f"| {scheme} | {val(scheme, '投资额', '{:g}')} | {val(scheme, '年化净收益', '{:g}')} | "
                f"{f.get('回收期', '—')} | {val(scheme, '减碳量', '{:g}')} | {val(scheme, '风险等级')} |"
            )

        budget_cite = f"[p{budget_pid}]" if budget_pid else ""
        lines += [
            "",
            "## 评审约束核对",
            f"- 年度可投资金：{self.budget_info.get('fund', '15')} 亿元；约束：回收期不超过 5 年、"
            f"风险等级不高于中、年减碳量不低于 5 万吨。{budget_cite}",
        ]
        for scheme, eligible, pb in dim:
            f = self.facts.get(scheme, {})
            cite = self._cite(scheme)
            if scheme == rec:
                lines.append(
                    f"- {scheme}：回收期 {f.get('回收期', '—')} 年、减碳 {f.get('减碳量', 0):g} 万吨、"
                    f"风险{f.get('风险等级', '—')}，全部满足，推荐。{cite}"
                )
            elif eligible:
                lines.append(
                    f"- {scheme}：回收期 {f.get('回收期', '—')} 年、减碳 {f.get('减碳量', 0):g} 万吨、"
                    f"风险{f.get('风险等级', '—')}，满足约束但回收期长于{rec}，列为备选。{cite}"
                )
            else:
                reasons = []
                if f.get("减碳量") is not None and f["减碳量"] < 5.0:
                    reasons.append(f"年减碳量 {f['减碳量']:g} 万吨低于 5 万吨门槛")
                if pb is not None and pb > 5.0:
                    reasons.append(f"回收期 {pb} 年超过 5 年")
                if f.get("投资额") is not None and f["投资额"] > fund:
                    reasons.append("投资额超过预算")
                if f.get("风险等级") == "高":
                    reasons.append("风险等级过高")
                lines.append(
                    f"- {scheme}：回收期 {f.get('回收期', '—')} 年、减碳 {f.get('减碳量', 0):g} 万吨、"
                    f"风险{f.get('风险等级', '—')}，未入围（{'；'.join(reasons) or '信息不足'}）。{cite}"
                )

        lines += ["", "## 风险提示"]
        rf = self.facts.get(rec, {})
        lines.append(
            f"- {rec}：主要风险为{str(rf.get('主要风险', '资料未载明')).rstrip('。')}；"
            f"缓解措施：{str(rf.get('缓解措施', '资料未载明')).rstrip('。')}{self._cite(rec)}"
        )
        for scheme, eligible, _pb in dim:
            if scheme != rec and eligible:
                lines.append(f"- {scheme} 满足约束，可作为下一财年备选项目，降低单一方案集中度。{self._cite(scheme)}")
        return "\n".join(lines)

    def _compose_depth(self) -> str:
        s = self.schemes
        a = s[0]
        b = s[1] if len(s) > 1 else None
        fa = self.facts.get(a, {})
        fb = self.facts.get(b, {}) if b else {}
        budget_pid = self.budget_info.get("source")

        def c(f, key, unit=""):
            if isinstance(f.get(key), (int, float)):
                return f"{f[key]:g}{unit}"
            return str(f.get(key)) if key in f else "—"

        lines = ["# 深度分析：海绵街区与微电网", "", "## 结论"]
        srcs = "".join(f"[p{x}]" for x in fa.get("sources", [])[:3])
        lines.append(
            f"建议优先投资「{a}」方案：回收期约 {fa.get('回收期', '—')} 年，风险等级{fa.get('风险等级', '—')}，"
            f"前期储备成熟、可立即开工；虽然年减碳量 {c(fa, '减碳量')} 万吨未达到 5 万吨门槛，"
            f"但其低风险与快速落地特征更适合作为 2027 年的压舱项目。{srcs}"
        )
        lines += ["", f"## {a}：深度画像"]
        lines.append(
            f"- 投资额 {c(fa, '投资额', ' 亿元')}，年化净收益 {c(fa, '年化净收益', ' 亿元')}，"
            f"由 calc 计算回收期 {fa.get('回收期', '—')} 年。"
        )
        lines.append(f"- 减碳量 {c(fa, '减碳量', ' 万吨/年')}，风险等级{fa.get('风险等级', '—')}。{self._cite(a)}")
        if "要点" in fa:
            lines.append(f"- 要点：{fa['要点']}")
        if "主要风险" in fa:
            lines.append(f"- 主要风险：{fa['主要风险']}")
        if "缓解措施" in fa:
            lines.append(f"- 缓解措施：{fa['缓解措施']}")
        if "进展" in fa:
            lines.append(f"- 进展：{fa['进展']}")
        if b:
            lines += ["", f"## {b}：对比观察"]
            lines.append(
                f"- 投资额 {c(fb, '投资额', ' 亿元')}，年化净收益 {c(fb, '年化净收益', ' 亿元')}，"
                f"回收期 {fb.get('回收期', '—')} 年，短于{a}。{self._cite(b)}"
            )
            lines.append(f"- 但{b}的风险等级与减碳量尚未核实，且建设周期更长；在信息不完整前不宜作为首选。")
        lines += [
            "",
            "## 评审约束",
            f"- 年度可投资金 {self.budget_info.get('fund', '15')} 亿元；回收期不超过 5 年、"
            f"风险等级不高于中、年减碳量不低于 5 万吨。"
            + (f"[p{budget_pid}]" if budget_pid else ""),
        ]
        return "\n".join(lines)

    def _compose_risk(self) -> str:
        s = self.schemes
        rec = None
        for scheme in s:
            f = self.facts.get(scheme, {})
            if f.get("风险等级") == "低" and "回收期" in f:
                rec = scheme
                break
        if rec is None:
            rec = s[0] if s else "—"
        fr = self.facts.get(rec, {})
        budget_pid = self.budget_info.get("source")
        srcs = "".join(f"[p{x}]" for x in fr.get("sources", [])[:2])
        if budget_pid:
            srcs += f"[p{budget_pid}]"

        lines = ["# 风险视角下的投资建议", "", "## 结论"]
        lines.append(
            f"从风险优先的角度，建议优先投资「{rec}」方案：风险等级{fr.get('风险等级', '—')}，"
            f"回收期 {fr.get('回收期', '—')} 年，处于可接受区间；年度可投资金 15 亿元、回收期不超过 5 年、"
            f"风险等级不高于中、年减碳量不低于 5 万吨的约束下，该方案确定性更高。{srcs}"
        )
        lines += ["", "## 各方案风险画像"]
        for scheme in s:
            f = self.facts.get(scheme, {})
            lines.append(
                f"- {scheme}：风险等级{f.get('风险等级', '—')}；主要风险：{str(f.get('主要风险', '资料未载明')).rstrip('。')}；"
                f"缓解措施：{str(f.get('缓解措施', '资料未载明')).rstrip('。')}{self._cite(scheme)}"
            )
        lines += ["", "## 回收期与减碳对比（已核实部分）"]
        for scheme in s:
            f = self.facts.get(scheme, {})
            if "回收期" in f:
                lines.append(
                    f"- {scheme}：回收期 {f['回收期']} 年，减碳量 {f.get('减碳量', 0):g} 万吨/年，"
                    f"投资额 {f.get('投资额', 0):g} 亿元。{self._cite(scheme)}"
                )
            else:
                lines.append(f"- {scheme}：成本与收益数据未在本次检索范围内打开，未计算回收期。")
        lines += [
            "",
            "## 约束核对",
            "- 年度可投资金：15 亿元；回收期不超过 5 年；风险等级不高于中；年减碳量不低于 5 万吨。"
            + (f"[p{budget_pid}]" if budget_pid else ""),
            "",
            "## 说明",
            "- 本策略以风险为先，成本与收益的核实范围小于全量对比，结论偏向低风险方案。",
        ]
        return "\n".join(lines)
