"""Run from repository root to check v6.0.5 HTTP contracts and refresh inventory."""

import ast
from pathlib import Path
import subprocess

BASE = "7ee8335d441471082b84f20d5f0012a0086e53cf"


def baseline(file):
    return subprocess.check_output(["git", "show", f"{BASE}:{file}"], text=True)


def routes(source):
    result = {}
    for function in ast.parse(source).body:
        for d in getattr(function, "decorator_list", []):
            if (
                isinstance(d, ast.Call)
                and isinstance(d.func, ast.Attribute)
                and d.func.attr in ("get", "post", "delete", "patch", "put")
            ):
                result[(d.func.attr.upper(), d.args[0].value)] = (
                    function.name,
                    d.lineno,
                )
    return result


def tables(source):
    return [
        n.value.value
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", "") == "__tablename__" for t in n.targets)
    ]


old = routes(baseline("app/main.py"))
rc = routes(Path("app/main.py").read_text())
assert old.keys() <= rc.keys()
before = tables(baseline("app/models.py"))
assert set(before) <= set(tables(Path("app/models.py").read_text()))
print("# HTTP 与存储兼容清单\n")
print(
    f"从 {BASE} 的 app/main.py 静态提取 {len(old)} 个 HTTP 方法和路径，以及 app/models.py 的 {len(before)} 个 ORM 表。候选保留所有入口。路径核对只证明接口仍存在，行为证据见回归矩阵。\n"
)
print(
    "原有 ORM 表包括 "
    + ", ".join(f"`{t}`" for t in before)
    + "。另有统一库和外部库兼容读取，外部 schema 随用户指定的数据源变化。\n"
)
print(
    "新增表为 inbox_state、inbox_headers、address_cards 和 agent_drafts。前三者按收件或通讯录首次使用创建，最后一个按审批工作流创建。表与队列共用 workbench.db。账户配置与代理访问令牌不写入这些表。\n"
)
print(
    "app.entry 优先处理 /health、/static、/inbox、/inbox/file、/address-book、/agent/review 和 /api/agent。满足条件的首页使用只读快照。其他入口委派给原业务应用。\n"
)
print("| 方法 | 路径 | v6.0.5 行 | RC 行 | 处理函数 |\n|---|---|---:|---:|---|")
for k, (f, l) in old.items():
    print(f"|{k[0]}|`{k[1]}`|{l}|{rc[k][1]}|`{rc[k][0]}`|")
print("\n## 业务服务模块\n")
for path in sorted(Path("app/services").glob("*.py")):
    if path.name != "__init__.py":
        print(f"- [{path.stem}](../{path})")
