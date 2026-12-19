"""从 SKILL.md 路由表 + api.py 公开函数生成完整端点注册表。

用法::

    python gen_endpoints.py <path/to/SKILL.md> <path/to/api.py> <path/to/endpoints.py>

路由表里的函数名有些写成 `` `foo` ``（无括号）、有些写成 `foo / bar`，
早期版本只匹配 `` `foo(` `` 会漏掉备胎/涨停池/期权等端点；本脚本改为
从路由表提取所有标识符，再与 api.py 的公开函数取并集。
"""
import ast
import re
import sys
from pathlib import Path


def main(skill_path, api_path, out_path):
    skill = Path(skill_path).read_text(encoding="utf-8")
    api_src = Path(api_path).read_text(encoding="utf-8")

    tree = ast.parse(api_src)
    public_funcs = {
        n.name for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
    }

    meta = {}
    for line in skill.splitlines():
        if not re.match(r"^\| (前置|\d+\.\d+|官方备胎扩展|备用源速查|估值公式|15\.1|16) \|", line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        section, funcs, desc, source = cells[0], cells[1], cells[2], cells[3]
        names = set(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", funcs))
        names |= set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?:/|\b)\s*", funcs))
        for name in names:
            if name in public_funcs:
                meta[name] = (section, desc, source)

    # 路由表未覆盖的公开函数（helper / 估值公式等）也纳入，保证全部可调用
    for name in public_funcs - set(meta):
        meta[name] = ("辅助", "上游内嵌实现（路由表未单列）", "本地/上游")

    header = "# Auto-generated from a-stock-data SKILL.md + api.py (V3.11.2).\n"
    lines = [header, "ENDPOINT_REGISTRY = {"]
    for name in sorted(meta):
        section, desc, source = meta[name]
        lines.append(f"    {name!r}: ({section!r}, {desc!r}, {source!r}),")
    lines.append("}")
    Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"endpoints: {len(meta)} (route-table: {len(set(meta) & (public_funcs & set(meta)))}, "
          f"extra helpers: {len(public_funcs - set(meta))})")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2], sys.argv[3])
