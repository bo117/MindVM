# Launch checklist

## Before going public (already done in repo)

- [x] MIT `LICENSE`
- [x] English-first `README.md` with hero visual, one-liner, benchmarks, quickstart, architecture
- [x] Chinese README kept as `README.zh-CN.md` and linked from English README
- [x] `docs/assets/terminal-demo.svg`, `architecture.svg`, `dashboard.png`, `social-preview.png`
- [x] Launch copy drafts: `show-hn.md`, `reddit.md`, `x-thread.md`, `zh-communities.md`
- [x] `.gitignore` excludes runtime state (`.mindvm/`, `.tmp/`, `__pycache__/`)
- [x] 15 tests pass; `bench` reproducible
- [ ] Repo visibility → public
- [ ] About description + topics + homepage set
- [ ] Release `v0.1.0` published
- [ ] Social preview uploaded (GitHub Settings → Social preview → upload `docs/assets/social-preview.png`; API cannot set it)
- [ ] Repo pinned on profile (GitHub profile → Customize pins; web UI only)

## Suggested launch sequence

1. **Launch day, morning US Pacific (≈ 22:00–00:00 Beijing)** — post Show HN first (`show-hn.md`), with URL = repo and the text as the first comment.
2. **+2–3 hours** — post to r/LocalLLaMA (`reddit.md`, first section). Reply to every comment for the first 24 h.
3. **+4–5 hours** — post X thread (`x-thread.md`) with `social-preview.png` / `dashboard.png`.
4. **+1 day** — r/AI_Agents and r/Python (different angle each, do not copy-paste the same body everywhere).
5. **+1–2 days** — Chinese communities (`zh-communities.md`): V2EX 分享创造, then 掘金/知乎 long-form.
6. **Ongoing** — open a "good first issue" or two; ship fixes from feedback as small commits and reply with links; keep an eye on Issues.

## Rules that protect the repo

- Never buy stars, join star-exchange groups, or run bots. GitHub removes fake stars and may flag the account; developers notice.
- Do not ask for upvotes/stars in posts — say what you built, what's measured, and what feedback you want.
- Post only where the project is on-topic and follow each community's self-promotion rules (some require text posts or mod approval).
- Disclose that you are the author.
- When someone reports a bug, reproduce it, fix it, add a test, and mention the fix in the thread.

## What to measure

- Stars over 48 h vs referrers (`Insights → Traffic`)
- Comments/questions → turn recurring questions into README FAQ entries
- Issues opened → label and respond fast

## Notes

- Commits currently use the author email configured in git (`bg20132513@qq.com`); it will be visible in the public history. Change with `git config user.email "bo117@users.noreply.github.com"` before future commits if preferred.
- Current README badges use shields.io (needs network to render on GitHub, which is fine for visitors).
