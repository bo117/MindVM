<div align="center">

# MindVM

**Virtual memory for LLM context, time-travel branches for agents, and tournament-style selection — in pure Python stdlib.**

[![License: MIT](https://img.shields.io/badge/License-MIT-3DA639.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](https://www.python.org/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0-22D3EE.svg)](#quickstart)
[![Tests: 15 passed](https://img.shields.io/badge/tests-15%20passed-34D399.svg)](#tests--benchmarks)
[![文档: 中文](https://img.shields.io/badge/文档-中文-blue.svg)](README.zh-CN.md)

![MindVM terminal demo](docs/assets/terminal-demo.svg)

</div>

MindVM is not another agent framework. It is a small **agent kernel** built around one idea: **treat the LLM context window like RAM and everything else like disk.**

- **Context VMM** — the context window is a hard-budget resident set; docs, tool results, skills and memories are immutable pages on disk. Pages are paged in and out with BM25 relevance + recency + importance + MMR diversity. Touching a non-resident page triggers a real **page fault** and swap-in, with accounting you can replay step by step.
- **Time-travel branches** — every step is an append-only DAG node. Forking a branch is one metadata row: **O(1), zero pages copied**. Rewind just moves a head pointer; diff compares two trajectories.
- **Tournament selection** — fork N strategy variants from the same checkpoint, run them with isolated memories, score answers on a 100-point rubric, promote the winner. It is beam search over agent trajectories.
- **Agent-native plumbing** — folder-based skills (isolated subprocesses), memory GC, an MCP-style JSON-RPC server, a local dashboard and a CLI. Offline and deterministic by default; pluggable to any real model.

> 中文文档见 [README.zh-CN.md](README.zh-CN.md)。

![MindVM dashboard](docs/assets/dashboard.png)

## Why this shape?

Most trending agent projects optimize one slice — compressing tool output, orchestrating parallel coding agents, or storing memories in a vector DB. MindVM swaps the ideas around and joins them with one mechanism: **pages**.

| What's hot | Usual approach | The MindVM swap |
|---|---|---|
| `context-mode`-style context saving | Hide bulky tool output behind a search tool | A real **paged virtual memory** for context: resident set, hard budget, page faults, swap-in/out, replayable page tables |
| `Orca` / multi-agent fleets | Run several coding agents in parallel git worktrees | **One kernel, forked timelines**: O(1) copy-on-write branches from any checkpoint + tournament scoring |
| Agent long-term memory (`hindsight`, `mem0`) | Shared vector store | Memory pages scoped by **branch lineage** (candidate futures can't leak into each other) + GC that merges near-duplicates and promotes frequently used ones |
| Agent-native tools (`sculta`, `mcpfs`) | MCP server / filesystem for agents | Pages are addressable as `p<N>`, skills are folders (`SKILL.md` + `run.py`), with an MCP-style stdio server built in |
| Agent observability | Logs / traces | Every step persists the exact **manifest** it saw (pages, tokens, reasons, faults, evictions) — inspect any step in the dashboard |

## Demo

The built-in offline task ships with a synthetic 10-document corpus:

> Compare three urban-resilience plans (Sponge Blocks, Microgrid, Heat Pump Retrofit), apply the city's 2027 budget and review rules, and recommend which one to fund first.

Three strategies fork from the same task checkpoint and compete on a 100-point rubric:

| Strategy | Score | What happened |
|---|---|---|
| breadth | **100.00 👑** | Read cost + risk of all three plans and the budget rules; computed paybacks 4.0 / 3.7 / 5.0 with the `calc` skill; correctly recommends Microgrid |
| risk | 71.67 | Read every risk brief, but only two cost briefs; recommends Heat Pump (lowest risk), missing one payback |
| depth | 66.67 | Deep-dives Sponge Blocks + Microgrid, skips Heat Pump entirely, recommends Sponge Blocks against the rules |

The champion branch takes 22 turns: 7 searches, 7 page opens, 8 page faults, 3 remembered pages, 1 recall, 1 answer — with the context never exceeding its 720-token budget (peak 719).

## Quickstart

Requires **Python 3.12+** on Windows / macOS / Linux. No `pip install`, no API key, no network.

```bash
git clone https://github.com/bo117/MindVM.git
cd MindVM

python start.py              # 1) run the offline demo (fresh SQLite db, 3 strategies, tournament, stats)
python start.py dash         # 2) open the dashboard at http://127.0.0.1:8765/
python start.py bench        # 3) reproduce the benchmark numbers below
```

More commands:

```bash
python start.py run "Compare 『Sponge Blocks』『Microgrid』『Heat Pump Retrofit』 and recommend one"   # single run
python start.py run "your own question" --tournament    # fork 3 strategies and pick a winner
python start.py show main~breadth                       # timeline of a branch
python start.py diff main~breadth main~risk             # what changed between two futures
python start.py search "microgrid storage"              # BM25 over pages
python start.py gc --branch main~breadth                # memory consolidation
python start.py mcp                                     # MCP-style JSON-RPC over stdio (12 tools)
python start.py stats | branches | demo | dash | bench
```

`python start.py` with no arguments runs the demo. All state lives in `./.mindvm/` (git-ignored).

## How it works

![MindVM architecture](docs/assets/architecture.svg)

### 1. Context virtual memory (`mindvm/vmm.py`)

- **Page pool** — every piece of knowledge is an immutable page: `task`, `doc`, `skill`, `memory`, `answer`, `tool_result`. Pages are content-addressed (`sha256(content)`), so identical pages are deduplicated across branches.
- **Resident-set assembly (`ContextVMM.assemble`)**:
  1. Mandatory pages: current task page, any fault-forced page, the newest step's page; the system prompt is accounted separately.
  2. Every other visible page is scored: `w_relevance·BM25 + w_recency·exp(-age/half_life) + w_importance + w_access·log1p(hits)`.
  3. Pages are added greedily with **MMR redundancy penalty** (`score − λ·max_jaccard`) while they fit; a page that doesn't fit is skipped and smaller ones are tried.
  4. Invariant: **`used_tokens <= budget` always holds**.
- **Page faults (`fault_in`)** — when `ctx.open(page_id)` or `skill.read` asks for a page that is not resident, the VMM forces it in, re-assembles the rest, records the `fault` and `evicted` pages, and writes an event.
- **Replayable manifests** — each step stores the manifest it saw (page ids, tokens, reasons, scores, loaded/evicted/faults); the dashboard lets you click any step and see exactly what the model could see at that moment.
- **Chinese + English retrieval** — a small BM25 implementation with CJK bigram tokenization and a 2× title boost (no FTS tokenizer pitfalls).

### 2. Time machine: fork / rewind / diff (`mindvm/store.py`, `mindvm/kernel.py`)

- Steps form an append-only DAG (`parent_id` + per-branch `head_step_id`). `fork` adds one branch row pointing at a checkpoint step: **zero pages copied**.
- `rewind` only moves the head pointer; abandoned history stays reachable.
- `diff_branches` compares common prefix, branch-only steps, new pages, final answers and scores.
- **Lineage-scoped memory**: memory pages carry `origin_branch`; only that branch and its descendants can see them. Candidate futures are strictly isolated — verified in tests and under concurrent load.

### 3. Tournament selection (`Kernel.run_tournament`)

Fork N candidates from the base branch head → run each with its own planner → score the answer on a 100-point rubric (coverage, computed paybacks, citations, conclusion, constraints, structure) → highest score becomes `champion` and the active branch. Every candidate and its per-check breakdown are persisted in `tournaments`.

### 4. Memory GC and skills

- **Memory GC** (`mindvm/memory.py`): within a lineage, memories with token Jaccard ≥ 0.72 are merged (highest-importance page kept, others archived and linked as `absorbed`); memories with `access_count ≥ 3` get promoted.
- **Folder skills** (`skills/<name>/SKILL.md` + `run.py`): YAML-ish frontmatter declares name/description/triggers/timeout. `skill.read` pages the instructions into context (procedural memory), `skill.invoke` runs `run.py` in a `python -I` isolated subprocess over JSON stdin/stdout. The bundled `calc` skill evaluates arithmetic with an AST whitelist.

### 5. Three entry points, one kernel

| Entry point | Files | Notes |
|---|---|---|
| CLI | `mindvm/cli.py`, `start.py` | demo / dash / run / mcp / stats / branches / show / search / gc / diff / bench |
| Dashboard | `mindvm/dashboard.py`, `mindvm/web/index.html` | stdlib `ThreadingHTTPServer` + single-page frontend: branches, timeline, context bar, resident pages, faults, tournaments, flight recorder, inspector. 0.5 s state cache invalidated on writes |
| MCP-style server | `mindvm/mcp_server.py` | JSON-RPC 2.0 over stdio: `initialize`, `tools/list` (12 tools), `tools/call` |

Dashboard interactions: click any timeline step to see that step's page table and swap events; click a resident page to read it; fork from a step or rewind to it; click a tournament candidate to switch to its branch; run a new tournament or GC from the header.

## Tests & benchmarks

```bash
python -m unittest discover -s tests -v      # 15 tests, ~6 s
python start.py bench --json .mindvm/bench_report.json
```

The 15 tests cover token estimation, Chinese BM25 ranking, content dedup/revival, corpus chunking, the VMM budget invariant, fork isolation / rewind / illegal rewind, end-to-end tournament determinism and isolation, the rubric, memory GC, the calc skill sandbox, action parsing, `CommandPlanner`, dashboard HTTP endpoints, the MCP stdio server and the CLI.

Latest run on a 4 vCPU Windows machine (Python 3.12.10; numbers vary by machine):

| Measurement | Result |
|---|---|
| Context efficiency (22-turn champion) | 15,422 resident tokens vs 71,010 full-context baseline → **−78.3%**, peak 719 / 720 |
| COW fork, 36 pages / 30.6 KB | **0.36 ms**, 0 pages copied (full snapshot serialize+write 0.53 ms) |
| COW fork, 436 pages / 172.3 KB (≈12× bigger pool) | **0.77 ms**, 0 pages copied (full snapshot **1.98 ms**, grows linearly) |
| Dashboard HTTP load, 16 threads × 40 mixed requests, separate server process | **220.7 QPS**, p50 20.9 ms, p95 260.7 ms, p99 514.6 ms, **0 errors** |
| Parallel tournaments, 4 processes sharing one SQLite page pool | serial 4.30 s → parallel 3.03 s = **1.42×**; raw CPU parallel ceiling on this box was **1.32×** (we reach **108%** of it); deterministic, **0** budget overflows, branch memory isolation passes |

The benchmark also drove real fixes: a per-request SQLite connection storm, `is_ancestor` parsing large step metadata, 5–6 autocommits per turn contending across processes (now one transaction per turn), the load generator and server sharing one GIL (server now runs in a separate process), and recomputing a 60 KB `/api/state` on every poll (now cached for 0.5 s and invalidated on writes).

**Where it aims to be better than the pieces it borrows from**

1. **Hard-budget context VM** — not "compress what you can", but paging with a page table, page faults, swap accounting and step-by-step replay; −78% tokens with a budget that can never be exceeded.
2. **O(1) copy-on-write forks** — enlarge the page pool 12× and forks stay sub-millisecond with zero copied pages; what-if exploration is almost free.
3. **Concurrent shared page pool** — parallel branch execution with deterministic results and strict memory isolation, reaching the box's raw CPU scaling ceiling.
4. **Zero dependencies, offline, deterministic** — the full tournament, dashboard and MCP server run with only the Python standard library.

## Plug in a real model

The default `--planner mock` is a deterministic offline planner so the demo works without keys. Two real backends are included:

```bash
# Any external command: receives the rendered resident context on stdin,
# prints one JSON action on stdout:
#   {"thought":"...","tool":"ctx.search","args":{...}}  or  {"thought":"...","final":"..."}
python start.py run "your task" --planner cmd --cmd "python my_model_wrapper.py"

# Any OpenAI-compatible /chat/completions endpoint
export MINDVM_BASE_URL="https://api.example.com/v1"
export MINDVM_API_KEY="sk-..."
export MINDVM_MODEL="your-model"
python start.py run "your task" --planner openai
```

The model only sees `render_context(manifest)` — the resident pages plus tool docs — and can reach other pages only through `ctx.open(page_id)`, so the budget and observability guarantees apply to real models too.

## MCP tools

`python start.py mcp` speaks newline-delimited JSON-RPC 2.0 on stdio and exposes 12 tools:
`mindvm_search`, `mindvm_open`, `mindvm_remember`, `mindvm_recall`, `mindvm_stats`, `mindvm_branches`, `mindvm_fork`, `mindvm_rewind`, `mindvm_diff`, `mindvm_gc`, `mindvm_skill_list`, `mindvm_skill_invoke`.

Example request:

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"mindvm_skill_invoke","arguments":{"name":"calc","args":{"expr":"14.8 / 4.0"}}}}
```

## Project layout

```
MindVM/
├─ start.py                  # the only launcher: python start.py [demo|dash|run|mcp|...]
├─ mindvm/
│  ├─ config.py              # paths, budgets, system prompt, VmmConfig
│  ├─ tokens.py              # CJK-aware token estimator
│  ├─ search.py              # BM25 with CJK bigram tokenizer
│  ├─ store.py               # SQLite (shared connection + RLock, WAL, transactions, pages/DAG/branches/events/tournaments)
│  ├─ vmm.py                 # context VM: assembly, MMR, page faults, rendering
│  ├─ kernel.py              # agent kernel: tools, fault accounting, fork/rewind/diff, tournament
│  ├─ planner.py             # offline deterministic planner (breadth / depth / risk + generic mode)
│  ├─ model.py               # model backends: CommandPlanner, OpenAICompatPlanner, action parsing
│  ├─ skills.py              # folder skills + isolated subprocess execution
│  ├─ memory.py              # memory GC (near-duplicate merge, promotion)
│  ├─ scoring.py             # generic 100-point rubric
│  ├─ demo.py                # corpus ingestion, demo rubric, run_demo
│  ├─ bench.py               # concurrency benchmark + comparisons
│  ├─ dashboard.py           # dashboard data layer, HTTP API, server
│  ├─ mcp_server.py          # MCP-style JSON-RPC over stdio
│  ├─ cli.py                 # argparse CLI
│  ├─ ui.py                  # terminal colors
│  └─ web/index.html         # single-page frontend (inline CSS/JS, no external assets)
├─ skills/calc/              # SKILL.md + AST-whitelisted calculator
├─ data/corpus/              # 10 synthetic documents (Chenwan City 2027 resilience plans)
├─ docs/assets/              # architecture, terminal demo, screenshots
├─ docs/launch/              # launch copy drafts (Show HN, Reddit, X, Chinese communities)
├─ tests/                    # test_core.py + test_interfaces.py
└─ .mindvm/                  # runtime data (git-ignored): demo.db, mindvm.db, bench_report.json
```

## Design notes and limits

- The demo planner is a **rule-based state machine**, not an LLM — that is what makes the offline demo deterministic. Use `--planner cmd/openai` for real reasoning.
- Token counts are a heuristic (≈1 token per CJK character, 1 per 4 other characters), not a specific tokenizer; swap `tokens.py` if you need exact counts.
- SQLite is a single-writer store: great for one machine and multiple processes; swap `store.py` if you need cross-machine sharing (the kernel and VMM don't depend on storage internals).
- Natural next steps: memory merge across branches, hybrid vector retrieval, capability allowlists for tools, live model chat inside the dashboard.

## License

[MIT](LICENSE) © 2026 bo117 — issues and PRs are welcome.
