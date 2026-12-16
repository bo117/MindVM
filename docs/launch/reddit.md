# Reddit drafts

> Read each subreddit's self-promotion rules before posting. Prefer a text post with the link at the end, disclose that you are the author, and answer comments instead of dropping links and leaving.

## r/LocalLLaMA

**Title:** I built an offline agent kernel that treats the context window like virtual memory (pure Python stdlib, no API key needed)

**Body:**

I've been experimenting with a different way to think about agent context: instead of stuffing everything into the prompt or hiding tool output behind a search tool, treat the context window like RAM and everything else like disk.

MindVM is a small agent kernel that does this:

- Hard token budget with a page table: docs, tool results, skills and memories are immutable pages; the resident set is rebuilt each step using BM25 + recency + importance + MMR diversity.
- Real page faults: calling `ctx.open(page_id)` on a non-resident page swaps it in and records what got evicted. Every step stores the manifest it saw, so the dashboard can replay exactly what the model could see.
- Copy-on-write branches: fork from any step costs one metadata row and zero page copies; memories are isolated by branch lineage; a tournament forks 3 strategies from one checkpoint and scores them with a 100-point rubric.
- Folder skills (`SKILL.md` + isolated subprocess), memory GC, an MCP-style stdio server (12 tools), and a deterministic offline planner so everything runs locally without keys.

Pure Python 3.12 standard library, MIT, zero dependencies. In the included demo (a synthetic 10-doc urban planning corpus), the champion branch uses 15,422 resident tokens vs 71,010 for a full-context baseline (−78.3%), peak 719/720 tokens.

`python start.py` runs the demo; `python start.py dash` opens the dashboard. I'd be curious whether the paging approach makes sense for local models with small context windows, and what you'd change about the eviction policy.

Repo: https://github.com/bo117/MindVM

## r/AI_Agents

**Title:** Forking agent trajectories instead of running separate sessions — a small experiment (MindVM, MIT)

**Body:**

Sharing a project I built after getting frustrated with agent orchestration tools that spin up separate sessions/worktrees for every what-if. MindVM keeps one agent kernel and forks its state instead:

- Steps are append-only DAG nodes; fork = one metadata row, 0 pages copied (0.36 ms), rewind = move a head pointer, diff compares two futures.
- Candidate branches have lineage-scoped memory, so one future can't leak memories into a sibling.
- A tournament runs N strategies from the same checkpoint, scores answers on a 100-point rubric, and promotes the winner — beam search over trajectories.
- Context is a paged virtual memory (hard budget, page faults, replayable per-step manifests) rather than an ever-growing prompt.
- MCP-style stdio server with 12 tools; dashboard for inspecting any step's page table; pure Python stdlib, offline demo, no API key.

Benchmark on a 4 vCPU box: 1.42× speedup running 4 tournaments in parallel against one shared SQLite page pool (the raw CPU ceiling on that box was 1.32×), deterministic results, 0 budget overflows, isolation passes.

Curious what agent-eval people think: is "fork from a checkpoint + rubric tournament" a useful primitive for evaluating agent policies, or do you prefer independent sessions? Feedback welcome.

Repo: https://github.com/bo117/MindVM

## r/Python

**Title:** MindVM – a stdlib-only agent kernel with SQLite WAL paging, CJK-aware BM25, an MCP stdio server and a zero-dependency dashboard

**Body:**

I wanted to see how far pure Python 3.12 stdlib could go for an agent-oriented system, so MindVM has zero third-party dependencies:

- `sqlite3` in WAL mode with a shared connection + RLock and one transaction per agent turn; content-addressed page dedup under concurrent writers (IntegrityError → reuse).
- A small BM25 index with CJK bigram tokenization (since default FTS tokenizers handle Chinese poorly).
- A paged context VMM with a hard token budget and real page-fault accounting.
- Copy-on-write branch DAG (fork / rewind / diff) and a tournament runner that picks the best of N strategies.
- A `ThreadingHTTPServer` dashboard with a single-file vanilla JS frontend, plus an MCP-style JSON-RPC server over stdio.
- 15 unittest cases and a concurrency benchmark script (`bench`).

Benchmarks from a 4 vCPU Windows machine: 78.3% fewer context tokens than full-context stuffing with a hard cap never exceeded; dashboard handles 640 mixed requests from 16 threads at 220 QPS with 0 errors; COW fork is 0.36 ms with 0 pages copied.

MIT licensed. Feedback on the SQLite concurrency approach and the benchmark methodology is especially welcome.

Repo: https://github.com/bo117/MindVM
