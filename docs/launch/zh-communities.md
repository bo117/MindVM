# 中文社区备选文案（英文首发后的二次扩散）

> 英文为主攻方向；中文圈作为二次扩散，建议在英文首发 1–2 天后发，避免同一天刷屏。按各社区规则调整标题与链接位置。

## V2EX · 分享创造

**标题：** 把上下文窗口当内存来管：MindVM，纯标准库的 Agent 上下文虚拟机 + 分叉时间机器

**正文：**

最近 GitHub 热榜几乎全是 Agent：编排舰队、上下文压缩、长期记忆、本地推理。我把几个思路反过来做成了一个纯 Python 标准库的小内核，起名 MindVM，MIT 开源：

- 上下文不是"能塞多少塞多少"：硬预算页表 + BM25/时效/重要性 + MMR 换页；`ctx.open()` 打开不在常驻集的页面会触发真正的缺页中断并换入换出；每一步都保存当时看到的 manifest，Dashboard 可以逐帧回放。
- 分支不是多开 agent：步骤是只追加 DAG，fork 只加一行元数据，0 页复制（实测 0.36ms）；记忆按分支谱系隔离；从同一检查点分叉 3 条策略跑锦标赛，100 分量表选冠军。
- 自带文件夹化技能（SKILL.md + 隔离 subprocess）、记忆 GC、MCP 风格 stdio 服务端（12 个工具）、本地 Web 面板；内置离线确定性规划器，不联网、不需要 API Key。

实测（4 vCPU Windows / Python 3.12）：22 轮冠军推演常驻 15,422 tokens vs 全量塞入 71,010（省 78.3%，峰值 719/720 永不超预算）；页面池扩大 12 倍后 fork 仍 0.77ms、0 页复制；本地面板 16 线程 640 混合请求 220 QPS、0 错误；4 进程共享页面池并发跑锦标赛 1.42× 加速（本机纯 CPU 并行上限 1.32×，达到 108%）。

零三方依赖，`python start.py` 直接跑演示，`python start.py dash` 打开面板，`python start.py bench` 复现实测数据。

仓库：https://github.com/bo117/MindVM （MIT，欢迎拍砖，尤其是换页策略和锦标赛评估的设计）

## 掘金 / 知乎（技术文章角度）

**标题：** 当 GitHub 热榜都在做 Agent，我把它们的思路反过来写了一个上下文虚拟机

**文章大纲：**

1. 热榜观察：context-mode 把工具输出挡在窗口外、Orca 用 worktree 并行多 agent、hindsight/mem0 做长期记忆、sculta/mcpfs 做 Agent 原生工具——各自解决了一段，但缺一个统一的"页面"抽象。
2. 核心设计 1：上下文虚拟内存——页表、硬预算、MMR 装配、缺页中断、每步 manifest 可回放；为什么 BM25 用中文二元组而不是默认 FTS 分词器。
3. 核心设计 2：写时复制分支 DAG——fork/rewind/diff、谱系隔离记忆、Beam Search 锦标赛。
4. 工程细节：SQLite WAL 并发（共享连接 + RLock + 每轮单事务 + 内容哈希并发去重）、子进程 `-I` 技能隔离、MCP stdio、纯标准库 Dashboard。
5. 压测与瓶颈排查：从 35 QPS / 6 错误到 220 QPS / 0 错误的四步修复；环境 CPU 并行上限校准（1.32×）与 MindVM 并行锦标赛（1.42×）。
6. 如何跑 demo / 接入真实模型（`--planner cmd` / `openai`）。

仓库：https://github.com/bo117/MindVM
