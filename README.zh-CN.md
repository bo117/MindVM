# MindVM · 思维虚拟机

> **English README:** [README.md](README.md) · **License:** [MIT](LICENSE) · **Repo:** https://github.com/bo117/MindVM

> 给 AI Agent 的**上下文虚拟内存**、**分叉时间机器**与**锦标赛选优**。
> 纯 Python 3.12 标准库，零第三方依赖，零联网。

![MindVM Dashboard](docs/assets/dashboard.png)

不抄任何一个热门项目的源码——只把它们的**核心思路换一换**，再拼成一个更完整的系统：

- `context-mode` 的做法是把工具输出"挡在上下文窗口外"；MindVM 把它升级成真正的**虚拟内存**：上下文窗口 = 物理内存，页面池 = 磁盘，有**页表、硬预算、MMR 换页、缺页中断、换入换出统计**。
- `Orca` / 多 Agent 舰队靠 git worktree 并行跑多个 agent；MindVM 把它收敛成**一个 Agent 内核的时间分叉**：检查点 O(1) 写时复制分叉，**Beam Search 式锦标赛**从同一检查点跑多条不同策略的轨迹，按 100 分量表选冠军。
- `hindsight` / `mem0` 做长期记忆；MindVM 把记忆做成**按分支谱系隔离的页面**：候选分支之间互不串味，GC 负责近似重复合并与高频晋升。
- `sculta` / `zword` / `mcpfs` 走"Agent 原生工具"路线；MindVM 自带 **MCP 风格 JSON-RPC over stdio 服务端**、**文件夹化技能**（`SKILL.md` + 隔离 `run.py` 子进程）和**本地可视化面板**。

---

## 1. 最近 GitHub 最火的 10 个项目在做什么

（2026-12-12 ~ 12-15 多份榜单快照综合；本机直连 github.com 受限，数据来自搜索快照交叉核对）

| # | 项目 | 方向 | MindVM 的"换一换" |
|---|------|------|-------------------|
| 1 | `stablyai/orca` | 多 coding agent 编排 / git worktree 并行 | 不做"agent 舰队"，做**单 Agent 的时间分叉 + 锦标赛** |
| 2 | `magnitudedev/magnitude` | 本地推理引擎（GPU/RAM/SSD 分层） | 把"分层存储"思想搬到**上下文窗口**：页面池 ↔ 常驻集 |
| 3 | `Niko1221/Strata` | 一键本地 LLM 桌面端 | 演示完全离线（内置确定性规划器），也支持外接模型 |
| 4 | `mksglu/context-mode` | 工具输出挡在上下文外（SQLite FTS5） | 升级为**带缺页中断与硬预算的上下文虚拟内存** |
| 5 | `hindsightai/hindsight` | Agent 长期记忆 | 记忆 = **分支谱系隔离的页面** + GC 合并/晋升 |
| 6 | `wrong-nebula/sculta` | 面向 Agent 的无头 3D 建模引擎 | 技能/记忆/页面全部**面向 Agent 原生设计**（JSON + 页面编号） |
| 7 | `heygen-com/hyperframes` | HTML/CSS → 确定性 MP4 | 所有推演**确定性可复现**（同输入同分、同轨迹） |
| 8 | `thesysdev/openui` | 生成式 UI 开放标准 | 本地 Dashboard 把上下文页表/分支/缺页**可视化**出来 |
| 9 | `langbot-app/LangBot` | 多平台 Agent 中枢 | CLI + HTTP 面板 + MCP + 文件夹技能，多入口共享同一内核 |
| 10 | `Decepticon` / `ARTEX` / `shannon` | 自主渗透测试 Agent | 安全上做**能力隔离**：技能子进程 `-I` 执行、AST 白名单计算、预算硬上限 |

同样值得关注：`career-ops`、`worldmonitor`、`t3code`、`openworker`、`graphify`、`icm-architect`、`ragflow`、`firecrawl`、`openui`、`mem0`。

---

## 2. 快速开始

```powershell
# 1) 默认命令：跑内置离线演示（重置 .mindvm\demo.db 并生成 3 条候选分支 + 锦标赛）
py D:\MindVM\start.py

# 2) 打开本地可视化面板（自动打开浏览器，默认 http://127.0.0.1:8765/）
py D:\MindVM\start.py dash

# 3) 运行自定义任务（内置离线规划器；或 --tournament 从当前分支分叉 3 策略选优）
py D:\MindVM\start.py run "对比『海绵街区』『微电网』『热泵改造』三个方案，给出投资建议"
py D:\MindVM\start.py run "任意问题" --tournament

# 4) 并发压测与对比基准
py D:\MindVM\start.py bench

# 5) 其他
py D:\MindVM\start.py stats
py D:\MindVM\start.py branches
py D:\MindVM\start.py show main~breadth      # 查看分支时间线
py D:\MindVM\start.py diff main~breadth main~risk
py D:\MindVM\start.py search "微电网 储能"
py D:\MindVM\start.py gc --branch main~breadth
py D:\MindVM\start.py mcp                    # MCP stdio 服务端（JSON-RPC 2.0 按行）
```

内置演示任务（`data/corpus/` 有 10 篇合成的"晨湾市 2027 城市韧性方案"档案）：

> 对比『海绵街区』『微电网』『热泵改造』三个方案，结合预算与评审标准，给出晨湾市 2027 年优先投资建议并说明理由。

三个策略 `breadth` / `depth` / `risk` 从**同一个任务检查点**分叉，各自检索、打开页面、调用 `calc` 技能、写记忆，最后按 100 分评分量表选出冠军：

| 策略 | 得分 | 发生了什么 |
|------|------|-----------|
| breadth（广度） | **100.00 👑** | 读全三方案的成本/风险 + 预算，算出三个回收期 4.0 / 3.7 / 5.0，正确推荐微电网 |
| risk（风险优先） | 71.67 | 读了全部风险但只读了两个方案成本，推荐了热泵改造，缺一个回收期 |
| depth（深度优先） | 66.67 | 深挖海绵街区与微电网，漏掉热泵改造，推荐不符合最优 |

---

## 3. 核心设计

```
               ┌───────────────────────────── 分支（写时复制，不可变步骤 DAG）─────────────────────────────┐
任务检查点 ──fork──▶ main~breadth ──▶ turn ──▶ turn ──▶ ... ──▶ answer(100) 👑
               ├──fork──▶ main~depth   ──▶ ... ──▶ answer(66.67)
               └──fork──▶ main~risk    ──▶ ... ──▶ answer(71.67)
                                │
               每一步：VMM 在硬预算内装配常驻页表（页 id / tokens / 原因 / 分数）
                       工具调用 → 缺页中断 → 记录 faults / loaded / evicted → 落库
```

### 3.1 上下文虚拟内存（`mindvm/vmm.py`）

- **页面池**：所有知识（`doc`）、技能说明（`skill`）、记忆（`memory`）、任务/答复/工具结果都是不可变页面，`sha256(content)` 内容寻址去重。
- **常驻集装配 `ContextVMM.assemble`**：
  1. 必选：当前任务页 + 缺页强制页 + 最新步骤页；系统提示单独计费；
  2. 其余页面按 `w_relevance·BM25 + w_recency·指数衰减 + w_importance + w_access·log(1+次数)` 打分；
  3. 贪心 **MMR 去冗**（`score - λ·max_jaccard`）逐页装入，放不下就跳过换下一个更小的；
  4. **不变量：`used_tokens <= budget` 永远成立**。
- **缺页中断 `fault_in`**：`ctx.open(page_id)` 或 `skill.read` 请求了不在常驻集的页面时，强制换入并重新装配其余页面，记录 `faults`、`evicted`，写入事件日志。
- **可视化**：每步步骤 meta 都保存当时的 `manifest`（entries + 原因 + 分数）与 `loaded / evicted / faults`，Dashboard 可逐帧回看"当时 Agent 到底看到了什么"。
- **中文检索**：自研 BM25（CJK 二元组切分，不依赖 FTS5 分词器），标题权重 ×2。

### 3.2 时间机器：分叉 / 回退 / 对比（`mindvm/store.py` + `kernel.py`）

- 步骤是只追加 DAG（`parent_id` + 每分支 `head_step_id`），`fork` 只是新增一行分支元数据并指向检查点步骤：**0 页复制、亚毫秒级**。
- `rewind` 只移动分支头指针（被回退的历史仍在步骤图中可追溯）。
- `diff_branches` 对比两条分支的共同前缀、各自新增步骤、新建页面、最终答复与得分。
- **记忆按分支谱系隔离**：`memory` 页带 `origin_branch`，只有该分支及其后代可见；候选分支互相看不见对方新写的记忆。

### 3.3 锦标赛（Beam Search 式选优）

`Kernel.run_tournament`：从基础分支当前头部分叉出 N 条候选分支 → 各自用独立规划器推演 → 用评分量表 `rubric_fn(answer)`（结构、覆盖率、计算准确、引用、结论、约束…）打分 → 最高分成为 `champion` 并设为活动分支，全部候选与分项写入 `tournaments` 表。

### 3.4 记忆与技能

- **记忆 GC**（`mindvm/memory.py`）：同一谱系内按 token Jaccard ≥ 0.72 合并近似重复记忆（保留重要度最高者、旧页归档并建 `absorbed` 链接）；`access_count ≥ 3` 的记忆自动晋升重要度。
- **文件夹化技能**（`skills/<name>/SKILL.md` + `run.py`）：frontmatter 声明 name/description/triggers/timeout；`skill.read` 把说明页换入上下文（示范程序性记忆分页），`skill.invoke` 用 `python -I` 隔离子进程执行、stdin/stdout JSON 通信；内置 `calc` 技能用 AST 白名单安全计算四则运算。

### 3.5 三个入口共享一个内核

| 入口 | 文件 | 说明 |
|------|------|------|
| CLI | `mindvm/cli.py` + `start.py` | demo / dash / run / mcp / stats / branches / show / search / gc / diff / bench |
| Dashboard | `mindvm/dashboard.py` + `mindvm/web/index.html` | 纯标准库 `ThreadingHTTPServer` + 单页前端：分支、时间线、上下文页表、锦标赛、飞行记录、页面/步骤检查器；0.5s 状态缓存、写操作主动失效 |
| MCP 风格服务 | `mindvm/mcp_server.py` | JSON-RPC 2.0 over stdio：`initialize` / `tools/list`（12 个工具）/ `tools/call`，可接入任意支持 MCP 的 Agent |

Dashboard 交互：点击任意时间线步骤查看**当时**的页表与换入/换出/缺页；点击常驻页看全文；步骤详情里可"从该步骤分叉"或"回退到该步"；锦标赛候选卡可一键切换查看对应分支；顶部可重新运行锦标赛、整理记忆。

---

## 4. 接入真实模型

默认 `--planner mock` 用离线确定性规划器（无需联网即可完整演示）。也支持：

```powershell
# 任意外部命令：把渲染后的常驻上下文从 stdin 传入，stdout 返回 JSON 动作
#   {"thought":"...","tool":"ctx.search","args":{...}} 或 {"thought":"...","final":"..."}
py D:\MindVM\start.py run "你的任务" --planner cmd --cmd "py my_model_wrapper.py"

# 任意 OpenAI 兼容 /chat/completions 接口
$env:MINDVM_BASE_URL = "https://api.example.com/v1"
$env:MINDVM_API_KEY  = "sk-..."
$env:MINDVM_MODEL    = "your-model"
py D:\MindVM\start.py run "你的任务" --planner openai
```

模型看不到内置状态，只能看到 `render_context(manifest)` 渲染出的常驻页面文本 + 工具清单，只能通过 `ctx.open(page_id)` 触发缺页换入，所以**预算与可解释性对真实模型同样生效**。

---

## 5. 测试与并发压测

### 单元/接口测试（15 项，全过）

```powershell
cd D:\MindVM
py -m unittest discover -s tests -v
```

覆盖：token 估算、中文 BM25 排序、内容去重与复活、分块入库、VMM 预算不变量、分叉隔离/回退/非法回退、demo 端到端锦标赛（确定性得分、每步预算、记忆隔离、共同检查点）、评分量表、GC 合并/晋升、calc 技能安全计算、动作解析、CommandPlanner、Dashboard HTTP 接口、MCP stdio 服务、CLI demo/stats。

### 并发压测与对比基准

```powershell
py D:\MindVM\start.py bench --json D:\MindVM\.mindvm\bench_report.json
```

最近一次本机实测（4 vCPU，Python 3.12.10，数字随机器波动）：

| 指标 | 结果 |
|------|------|
| 上下文虚拟内存效率（冠军分支 22 轮） | 实际常驻合计 **15,422 tok**（峰值 719 / 硬预算 720） vs "每步全量塞入可见页面"基线 **71,010 tok**（峰值 5,059）→ **省 78.3% tokens**，且峰值永不越界 |
| COW 分叉（页面池 36 页 / 30.6 KB） | MindVM **0.36 ms**（0 页复制） vs 全量快照序列化+落盘 0.53 ms（1.5×） |
| COW 分叉（页面池 436 页 / 172.3 KB，扩大 ~12×） | MindVM **0.77 ms**（0 页复制） vs 全量快照 **1.98 ms**（2.6×，且快照成本随状态线性增长） |
| Dashboard HTTP 并发混合读写（16 线程 × 40 = 640 请求，独立服务进程） | **220.7 QPS** · p50 20.9 ms · p95 260.7 ms · p99 514.6 ms · **0 错误** |
| 多进程共享同一 SQLite 页面池并行锦标赛（4 进程 × 3 候选分支 × 2 轮 = 8 场） | 串行 4.30 s → 并行 3.03 s，**1.42× 加速**；结果确定性通过；预算越界步骤 0；分支记忆隔离通过 |
| 环境纯 Python CPU 并行上限校准（同 4 进程） | 1.32× → MindVM 并发锦标赛达到环境并行上限的 **108%** |

基准还驱动我们修掉了几个真实瓶颈：每请求新建 SQLite 连接/重复 `PRAGMA` 造成的锁风暴、`is_ancestor` 反序列化大 meta 拖慢分叉、每轮 5~6 次自动提交导致的跨进程写锁竞争（改为每轮单事务）、Dashboard 服务端与压测客户端同进程抢 GIL（拆成子进程）、以及 `/api/state` 60KB 响应的高频重算（加 0.5s TTL 缓存 + 写失效）。

**我们比别人好的点（总结）**

1. **硬预算上下文虚拟内存**：不是"尽量压缩"，而是带页表、缺页中断、换入换出和可回放页表的 OS 级抽象，token 省 ~78% 且永不超预算。
2. **O(1) 写时复制分叉**：状态放大 12 倍，分叉仍是亚毫秒级、0 页复制；多假设推演/锦标赛成本几乎为零。
3. **共享页面池的多进程并发**：分支间记忆严格隔离、结果确定，并行效率达到/超过本机纯 CPU 上限。
4. **离线确定性 + 零依赖**：纯标准库、离线可跑完整锦标赛与可视化，同时留好真实模型与 MCP 接口。

---

## 6. 目录结构

```
D:\MindVM\
├─ start.py                  # 唯一启动器（py start.py [demo|dash|run|mcp|...]）
├─ README.md
├─ mindvm\
│  ├─ config.py              # 路径 / 预算 / 系统提示 / VmmConfig
│  ├─ tokens.py              # CJK 感知 token 估算
│  ├─ search.py              # 中文二元组 BM25
│  ├─ store.py               # SQLite（共享连接+RLock、WAL、事务、页面/DAG/分支/事件/锦标赛）
│  ├─ vmm.py                 # 上下文虚拟内存（装配、MMR、缺页换入、渲染）
│  ├─ kernel.py              # Agent 内核（工具、缺页记账、分叉/回退/diff、锦标赛）
│  ├─ planner.py             # 离线确定性规划器（breadth / depth / risk + 通用模式）
│  ├─ model.py               # 模型后端：CommandPlanner / OpenAICompatPlanner / 动作解析
│  ├─ skills.py              # 文件夹技能加载与隔离子进程执行
│  ├─ memory.py              # 记忆 GC（近似合并 / 高频晋升）
│  ├─ scoring.py             # 通用 100 分量表
│  ├─ demo.py                # 语料入库 + 演示任务评分量表 + run_demo
│  ├─ bench.py               # 并发压测与对比基准
│  ├─ dashboard.py           # Dashboard 数据层 + HTTP API + 服务器
│  ├─ mcp_server.py          # MCP 风格 JSON-RPC over stdio
│  ├─ cli.py                 # argparse 命令行
│  ├─ ui.py                  # 终端配色
│  └─ web\index.html         # 单页前端（内联 CSS/JS，无外部资源）
├─ skills\calc\SKILL.md      # 技能声明
├─ skills\calc\run.py        # AST 白名单安全计算器
├─ data\corpus\*.md          # 10 篇合成语料（晨湾市 2027 城市韧性方案档案）
├─ tests\test_core.py        # 核心测试
├─ tests\test_interfaces.py  # 模型/Dashboard/MCP/CLI 测试
└─ .mindvm\                  # 运行时生成：demo.db、mindvm.db、bench_report.json
```

## 7. 设计边界与后续

- 演示规划器是**规则状态机**而非语言模型，用来保证离线可复现；真实推理请走 `--planner cmd/openai`。
- token 数是启发式估算（CJK 1 字≈1 token，其余 4 字符≈1 token），不是具体模型 tokenizer；接口可按需替换 `tokens.py`。
- SQLite 单写者模型适合单机多进程；如需跨机共享，可替换 `store.py` 为远程存储（内核/VMM 不依赖具体存储实现）。
- 可能的下一步：跨分支 `merge` 记忆、向量/混合检索、工具调用的 capability 白名单、Dashboard 内接入真实模型对话。
