"""终端配色小工具：非 TTY 或设置 NO_COLOR 时自动退化为纯文本。"""

from __future__ import annotations

import os
import sys

_CODES = {
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "white": "37",
    "gray": "90",
}


def colors_enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return sys.stdout.isatty()
    except Exception:  # noqa: BLE001
        return False


def c(text, color: str = "", bold: bool = False) -> str:
    if not colors_enabled():
        return str(text)
    parts = []
    if bold or color == "bold":
        parts.append("1")
    if color in _CODES and color != "bold":
        parts.append(_CODES[color])
    if not parts:
        return str(text)
    return f"\x1b[{';'.join(parts)}m{text}\x1b[0m"


def dim(text) -> str:
    return c(text, "gray")


def bold(text) -> str:
    return c(text, "bold")


def green(text) -> str:
    return c(text, "green")


def cyan(text) -> str:
    return c(text, "cyan")


def yellow(text) -> str:
    return c(text, "yellow")


def magenta(text) -> str:
    return c(text, "magenta")


def red(text) -> str:
    return c(text, "red")
