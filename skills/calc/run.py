"""calc 技能执行器：读取 stdin 的 JSON {"expr": "..."}，输出 {"ok": true, "result": "..."}。"""

import ast
import json
import sys

_BIN_OPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a ** b,
}
_UNARY_OPS = {ast.UAdd: lambda a: +a, ast.USub: lambda a: -a}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        raise ValueError("只允许数字常量")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("指数过大")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval(node.operand))
    raise ValueError("不支持的表达式")


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    try:
        raw = sys.stdin.read() or "{}"
        args = json.loads(raw)
        expr = str(args.get("expr", "")).strip()
        if not expr:
            raise ValueError("缺少 expr")
        if len(expr) > 200:
            raise ValueError("表达式过长")
        tree = ast.parse(expr, mode="eval")
        value = _eval(tree)
        if isinstance(value, float):
            value = round(value, 4)
        print(json.dumps({"ok": True, "result": str(value)}, ensure_ascii=False))
    except ZeroDivisionError:
        print(json.dumps({"ok": False, "error": "除数不能为 0"}, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
