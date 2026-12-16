#!/usr/bin/env python3
"""MindVM 启动器。

用法：
    py D:\\MindVM\\start.py                 # 运行内置离线演示（默认）
    py D:\\MindVM\\start.py demo            # 同上
    py D:\\MindVM\\start.py dash            # 启动本地可视化面板
    py D:\\MindVM\\start.py run "任务文本"   # 运行自定义任务
    py D:\\MindVM\\start.py mcp             # 启动 MCP stdio 服务
    py D:\\MindVM\\start.py --help
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    _force_utf8()
    from mindvm.cli import main

    sys.exit(main())
