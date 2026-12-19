"""从 a-stock-data 的 SKILL.md 重新抽取 api.py（升级数据源实现时用）。

用法::

    python extract_skill.py <path/to/SKILL.md> <path/to/api.py>

策略：抽取全部 ```python 代码块，保留 import、函数/类定义与安全的模块级常量赋值，
剔除演示语句（网络请求、print、链式下标等），保证 import api 无副作用。
上游可选依赖 mootdx / baostock 在生成的 api.py 顶部以 try/except 包裹。
"""
import ast
import re
import sys
from pathlib import Path

SAFE_CALLS = {
    "re.compile", "requests.Session", "threading.Lock", "timezone", "timedelta",
    "datetime.timezone", "datetime.timedelta", "_dt.timezone", "_dt.timedelta",
    "os.environ.get", "Counter", "set", "dict", "list", "tuple", "frozenset",
    "split", "Path", "getLogger", "logging.getLogger",
}
UNSAFE_NODES = (ast.Subscript, ast.IfExp, ast.ListComp, ast.SetComp,
                ast.DictComp, ast.GeneratorExp, ast.Await, ast.Yield, ast.YieldFrom)

# 上游已知缺陷的本地修正：重新抽取后自动应用，避免手工改动 api.py 时丢失。
POST_PATCHES = [
    (
        # v3.11.2：上交所 dateTx 只认 YYYY-MM-DD，传 20261218 会拿到空数据；
        # 同目录其他备胎（margin_trading_backup / bse_quote_backup）都接受紧凑写法。
        "    out = {'date': trade_date, 'sse_raw': '', 'szse': []}\n",
        "    # 本地修正：上交所 dateTx 只认 YYYY-MM-DD，8 位紧凑写法（20261218）先规整，避免返回空数据\n"
        "    _text_date = str(trade_date)\n"
        "    if len(_text_date) == 8 and _text_date.isdigit():\n"
        "        trade_date = _text_date[:4] + '-' + _text_date[4:6] + '-' + _text_date[6:]\n"
        "    out = {'date': trade_date, 'sse_raw': '', 'szse': []}\n",
    ),
    (
        # v3.11.2：上交所非交易日 / 未发布时 fileContents 为 null，默认值 [] 不生效，
        # '\n'.join(None) 会抛 TypeError。
        ".get('fileContents', []))",
        ".get('fileContents') or [])",
    ),
]


def apply_post_patches(source: str) -> str:
    for old, new in POST_PATCHES:
        if old not in source:
            raise SystemExit(f"POST_PATCHES 未命中（上游代码可能已变更）: {old[:60]!r}")
        source = source.replace(old, new, 1)
    return source


HEADER = '''"""
A股全栈数据工具包（16 层 / 106 端点）— 内嵌实现

本文件由 a-stock-data V{version} 的 SKILL.md 内嵌 Python 代码块自动抽取而成，
保持上游实现原样（仅做可选依赖容错与去除演示代码）。上游项目：

    https://github.com/simonlin1212/a-stock-data
    作者：Simon 林，许可证：Apache License 2.0

请勿手工改动本文件；如需升级数据源实现，请替换上游 SKILL.md 后重新抽取。
对外统一入口见同目录 __init__.py 与 provider.py。
"""
import socket
try:
    from mootdx.quotes import Quotes
except ImportError:  # 可选依赖：仅 §1.7 mootdx 行情 / §6.1-6.2 财务 F10 需要
    Quotes = None
try:
    import baostock as bs
except ImportError:  # 可选依赖：仅 §6.5/§6.6 估值历史与基本信息需要
    bs = None
'''


def safe_value(node):
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            f = sub.func
            if isinstance(f, ast.Name):
                name = f.id
            elif isinstance(f, ast.Attribute):
                parts, cur = [], f
                while isinstance(cur, ast.Attribute):
                    parts.append(cur.attr)
                    cur = cur.value
                name = ".".join(reversed(parts + ([cur.id] if isinstance(cur, ast.Name) else [])))
            else:
                continue
            if name not in SAFE_CALLS and name.split(".")[-1] not in SAFE_CALLS:
                return False
        elif isinstance(sub, UNSAFE_NODES):
            return False
    return True


def _skill_version(text: str) -> str:
    """从 SKILL.md 的 YAML 头读取版本号，写进生成文件头部。"""
    match = re.search(r"^version:\s*([\d.]+)", text, re.M)
    return match.group(1) if match else "unknown"


def main(skill_path, out_path):
    text = Path(skill_path).read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)\n```", text, re.S)
    kept, fn_index, imports_seen, dropped = [], {}, set(), 0

    for block in blocks:
        tree = ast.parse(block)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name in fn_index:
                    kept[fn_index[node.name]] = node
                else:
                    fn_index[node.name] = len(kept)
                    kept.append(node)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                key = ast.dump(node)
                if key not in imports_seen:
                    imports_seen.add(key)
                    kept.append(node)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                if node.value is not None and safe_value(node.value):
                    kept.append(node)
                else:
                    dropped += 1

    # 头部已用 try/except 重新声明这两个可选依赖，移除原始裸 import
    kept = [n for n in kept if not (
        (isinstance(n, ast.Import) and any(a.name in ("mootdx.quotes", "baostock") for a in n.names))
        or (isinstance(n, ast.ImportFrom) and n.module == "mootdx.quotes")
    )]
    module = ast.Module(body=kept, type_ignores=[])
    ast.fix_missing_locations(module)
    source = HEADER.format(version=_skill_version(text)) + ast.unparse(module) + "\n"
    source = apply_post_patches(source)
    compile(source, str(out_path), "exec")
    Path(out_path).write_text(source, encoding="utf-8")
    print(f"extracted {len(blocks)} blocks -> {out_path}: "
          f"{len(fn_index)} functions/classes, dropped {dropped} demo assignments; compile OK")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
