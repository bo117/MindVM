# Show HN draft

**Title:** Show HN: MindVM – Context virtual memory and time-travel branches for AI agents

**URL:** https://github.com/bo117/MindVM

**First comment (post as the author):**

I built MindVM because most agent tooling treats the context window as something to stuff, rather than a resource to manage. Two ideas from recent projects stuck with me: hiding bulky tool output behind a search tool, and running parallel agents in isolated worktrees. I wanted to flip both and join them with one mechanism — pages.

- **Context virtual memory instead of "compress what you can".** The context window is a hard-budget resident set. Docs, tool results, skills and memories are immutable pages on disk. Pages are paged in with BM25 relevance + recency + importance + an MMR diversity penalty, and `ctx.open()` on a non-resident page triggers a real page fault and swap-in. Every step persists the manifest it saw (page ids, tokens, reasons, faults, evictions), so you can click any step in the dashboard and see exactly what the model could see at that moment.
- **Time-travel branches instead of an agent fleet.** Steps form an append-only DAG. Forking a branch is one metadata row — zero pages copied. Memories are scoped by branch lineage so candidate futures cannot leak into each other. A tournament forks N strategy variants from the same checkpoint, scores their answers on a 100-point rubric, and promotes the winner.
- **Agent-native plumbing.** Folder skills (`SKILL.md` + isolated `run.py` subprocess), memory GC, an MCP-style JSON-RPC server over stdio (12 tools), a local dashboard, and a deterministic offline planner so the demo runs without an API key.

Everything is pure Python 3.12 standard library, MIT, zero dependencies. `python start.py` runs a 3-strategy offline tournament on a synthetic 10-document corpus; `python start.py dash` opens the dashboard; `python start.py bench` reproduces the benchmarks.

Numbers from my 4 vCPU Windows box (all reproducible with `bench`):

- 22-turn champion run: 15,422 resident tokens vs a 71,010 full-context baseline (−78.3%), peak 719/720 tokens.
- Copy-on-write fork: 0.36 ms, 0 pages copied. With the page pool grown ~12× it is still 0.77 ms and 0 pages copied, while a full snapshot copy grows from 0.53 to 1.98 ms.
- Dashboard HTTP: 220.7 QPS over 640 mixed requests across 16 threads, 0 errors.
- Four processes running tournaments against one shared SQLite page pool: 1.42× speedup. A raw CPU-bound parallel baseline on the same box topped out at 1.32×, so it is at the hardware ceiling; results are deterministic, 0 budget overflows, and branch memory isolation holds.

I'd love feedback on:

1. The paging policy — is relevance + recency + importance + MMR the right primitive for agent context, or what would you swap in?
2. Whether the branch + tournament model is actually useful for agent evals compared with running separate sessions.
3. What's missing before plugging in a real model — `--planner cmd` and `--planner openai` exist, but the offline planner is what the demo exercises.

Repo: https://github.com/bo117/MindVM (MIT)
