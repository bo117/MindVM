"""全局配置与路径。所有数据都落在 D 盘项目目录内，不依赖 C 盘。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

APP_NAME = "MindVM"
VERSION = "0.1.0"

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CORPUS_DIR = DATA_DIR / "corpus"
SKILLS_DIR = ROOT / "skills"
STATE_DIR = ROOT / ".mindvm"
DEMO_DB = STATE_DIR / "demo.db"
MAIN_DB = STATE_DIR / "mindvm.db"
WEB_DIR = Path(__file__).resolve().parent / "web"

SYSTEM_PROMPT = (
    "你是 MindVM 中的研究助理。只依据上下文里常驻的页面作答；"
    "引用来源时写成 [p页面编号]；遇到数字计算必须调用 calc 技能；"
    "先检索、再打开页面、把关键事实写入记忆、最后给出结论。"
)

DEMO_TASK = (
    "对比『海绵街区』『微电网』『热泵改造』三个方案，结合预算与评审标准，"
    "给出晨湾市 2027 年优先投资建议并说明理由。"
)

DEFAULT_BUDGET = 720
DEFAULT_MAX_STEPS = 26

DEFAULT_PORT = 8765


@dataclass
class VmmConfig:
    """上下文虚拟内存的预算与打分权重。"""

    budget_tokens: int = DEFAULT_BUDGET
    w_relevance: float = 1.0
    w_recency: float = 0.45
    w_importance: float = 0.35
    w_access: float = 0.10
    diversity_lambda: float = 0.35
    recency_half_life: float = 6.0
