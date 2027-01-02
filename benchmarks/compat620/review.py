"""Compare tagged interfaces and summarize paired.py output. Run at repository root."""

import ast
import io
import json
import statistics
import subprocess
import sys
import tarfile
from pathlib import Path

A = "7ee8335d441471082b84f20d5f0012a0086e53cf"
B = "f35d467ad0c6b1c1d51c58be04eb5e39018b2d90"


def inventory(ref):
    tree = subprocess.check_output(["git", "archive", ref, "app", "scripts", "skills"])
    result = {
        "templates": set(),
        "skills": set(),
        "tests": set(),
        "tables": set(),
        "routes": {},
    }
    with tarfile.open(fileobj=io.BytesIO(tree)) as archive:
        for f in archive:
            if not f.isfile():
                continue
            name = f.name
            if name.startswith("app/templates/"):
                result["templates"].add(name)
            if name.endswith("/SKILL.md"):
                result["skills"].add(name)
            if name not in ("app/models.py", "app/main.py") and not (
                name.startswith("scripts/test") and name.endswith(".py")
            ):
                continue
            module = ast.parse(archive.extractfile(f).read())
            for node in module.body:
                if isinstance(node, ast.ClassDef):
                    for m in node.body:
                        if isinstance(m, ast.Assign) and any(
                            getattr(t, "id", "") == "__tablename__" for t in m.targets
                        ):
                            result["tables"].add(m.value.value)
                        if isinstance(
                            m, (ast.FunctionDef, ast.AsyncFunctionDef)
                        ) and m.name.startswith("test_"):
                            result["tests"].add((name, node.name, m.name))
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if name.startswith("scripts/test") and node.name.startswith("test_"):
                    result["tests"].add((name, "", node.name))
                if name != "app/main.py":
                    continue
                for d in node.decorator_list:
                    if (
                        isinstance(d, ast.Call)
                        and isinstance(d.func, ast.Attribute)
                        and d.func.attr in ("get", "post", "delete", "patch", "put")
                    ):
                        key = d.func.attr.upper() + " " + d.args[0].value
                        args = node.args.args + node.args.kwonlyargs
                        defaults = (
                            [None] * (len(node.args.args) - len(node.args.defaults))
                            + node.args.defaults
                            + node.args.kw_defaults
                        )
                        result["routes"][key] = [
                            arg.arg
                            for arg, default in zip(args, defaults)
                            if not (
                                isinstance(default, ast.Call)
                                and getattr(default.func, "id", "") == "Depends"
                            )
                        ]
    return result


inventory_only = sys.argv[1:2] == ["--inventory-only"]
old, new = map(inventory, (A, sys.argv[2] if inventory_only else B))
summary = {}
for key in old:
    before, after = map(set, (old[key], new[key]))
    summary[key] = {
        "before": len(before),
        "after": len(after),
        "missing": sorted(before - after),
    }
summary["changed_parameter_names"] = [
    k for k, v in old["routes"].items() if new["routes"].get(k) != v
]
summary["tables_added"] = sorted(new["tables"] - old["tables"])
print(json.dumps(summary, ensure_ascii=False, indent=2))
if inventory_only:
    raise SystemExit(0)
meta, *runs = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
assert "".join(r["label"] for r in runs) == meta["order"]
for label in "AB":
    rows = [r for r in runs if r["label"] == label]
    print(label, "n", len(rows), "median / max")

    def report(title, values):
        print(title, round(statistics.median(values), 3), round(max(values), 3))

    report("ready_ms", [r["ready_ms"] for r in rows])
    report("idle_CPU_ms_5s", [r["delta"]["cpu_ms"] for r in rows])
    for part in ["rss", "pss"]:
        report("idle_" + part + "_MiB", [r["idle"][part] / 2**20 for r in rows])
        report(
            "active_" + part + "_MiB",
            [r["pages"]["/rules"]["after"][part] / 2**20 for r in rows],
        )
    for path in meta["pages"]:
        report("first_ms " + path, [r["pages"][path]["ms"][0] for r in rows])
        report(
            "repeat_ms " + path, [v for r in rows for v in r["pages"][path]["ms"][1:]]
        )
    report(
        "ready_plus_dashboard_ms",
        [r["ready_ms"] + r["pages"]["/"]["ms"][0] for r in rows],
    )
    report(
        "ready_plus_first_requests_ms",
        [
            r["ready_ms"] + sum(page["ms"][0] for page in r["pages"].values())
            for r in rows
        ],
    )
