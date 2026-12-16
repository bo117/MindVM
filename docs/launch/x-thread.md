# X / Twitter thread

**1/**
Most agent tools treat the context window as something to stuff.

I tried the opposite: treat it like RAM, and everything else like disk.

MindVM — context virtual memory + time-travel branches + tournament selection for AI agents. Pure Python stdlib, zero deps.

[attach docs/assets/social-preview.png]

**2/**
Context is a hard-budget resident set.

Docs, tool results, skills and memories are immutable pages. BM25 + recency + importance + MMR decide what stays.

`ctx.open()` on a non-resident page throws a real page fault and swaps in. Every step stores its manifest → replayable.

[attach docs/assets/dashboard.png]

**3/**
Forking a branch is one metadata row.

0.36 ms. 0 pages copied. Even with the page pool 12× bigger: 0.77 ms, still 0 pages copied (a full snapshot copy grows 2.6× and keeps growing).

Fork 3 strategies from one checkpoint → score with a 100-point rubric → promote the winner.

**4/**
Memories are scoped by branch lineage, so candidate futures never leak into each other.

Memory GC merges near-duplicates and promotes frequently used pages. Skills are folders: SKILL.md + isolated run.py subprocess. MCP-style stdio server included (12 tools).

**5/**
Numbers from a 4 vCPU box (reproducible with `python start.py bench`):

• 78.3% fewer context tokens vs full-context stuffing (hard cap never exceeded)
• 220 QPS dashboard, 0 errors
• 4-process tournaments: 1.42× speedup = 108% of the raw CPU ceiling
• 15 tests passing

**6/**
One command, fully offline, no API key:

`python start.py` → 3-strategy demo
`python start.py dash` → local dashboard
`python start.py bench` → benchmarks

MIT · zero dependencies · Python 3.12 stdlib only.

Repo: https://github.com/bo117/MindVM

Feedback welcome — especially on the paging policy.
