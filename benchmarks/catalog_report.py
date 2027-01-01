"""Recompute RC3 acceptance from raw records only. Python 3.12 standard library."""

import argparse
import json
from math import ceil, isfinite
from pathlib import Path
from statistics import median

ROOT = Path(__file__).with_name("results") / "catalog"
VERSIONS = (
    "7b9a3ad9b17361ea5642891f1359d4f0a1e2799d",
    "69f1fc868adcd5508f383a468d0c488594c70d53",
    "7a54b8dcc8b2a0937d29118185a0f25f41dc82d9",
)
IMAGES = (
    "0cb51f5689783dbca7fe682667fdfe348c26be5ff73781227ce70c37c82fea7d",
    "b55b2779901ca44381c37383408c51b4419ac30a76fde2f6fcf8e4554ccb8b9c",
    "33c9ce1beeb518d6b50dd779fa2219e029034a48244eef098dc6f4269b44810c",
)
ORDER = ("123", "321", "231", "132", "312", "213")
PAGES = (
    "/",
    "/inbox",
    "/address-book",
    "/crm?library=dealer",
    "/send-records",
    "/templates",
    "/settings",
    "/planner",
)


def read(name):
    return json.loads((ROOT / name).read_text())


def lines(name):
    return [json.loads(s) for s in (ROOT / name).read_text().splitlines()]


def percentiles(seq, n):
    vals = sorted(seq)
    assert len(vals) == n and all(isfinite(x) and x >= 0 for x in vals)
    return [round(vals[ceil(q * n) - 1], 3) for q in (0.5, 0.95)]


def contention():
    raw = read("contention.json")
    samples = raw["pairs"]
    assert len(samples) == 20 and raw["cpu_max"] == "400000 100000"
    for i, round_ in enumerate(samples):
        assert list(round_) == ["rc" + k for k in ORDER[i % 6]]
    out = {}
    for label in ("rc1", "rc2", "rc3"):
        group = [x[label] for x in samples]
        assert all(
            0 < row["ready"] < row["checked"]
            and row["worker_cpu_ms"] > 0
            and row["browser"][2] > 0
            for row in group
        )

        def p(f):
            return percentiles((f(s) for s in group), 20)

        result = {
            k: p(lambda s: s[k])
            for k in ("ready", "checked", "service_cpu_ms", "worker_cpu_ms")
        }
        assert result == raw[label]
        result["over_1500"] = sum(s["checked"] > 1500 for s in group)
        result["p95_met"] = result["checked"][1] <= 1500
        result["ttfb_ms"] = p(lambda s: s["navigation"][0])
        result["ready_to_check_ms"] = p(lambda s: s["checked"] - s["ready"])
        result["worker_cpu_per_elapsed"] = p(
            lambda s: s["worker_cpu_ms"] / s["checked"]
        )
        for process in ("browser", "service"):
            for i, k in enumerate(("rss", "pss")):
                result[process + "_" + k + "_MiB"] = p(lambda s: s[process][i] / 2**20)
        out[label] = result
    out["rc3_faster_than_rc2"] = sum(
        r["rc3"]["checked"] < r["rc2"]["checked"] for r in samples
    )
    return out


def steps(row):
    first = {p: v["ms"] for p, v in row["pages"].items()}
    three = sum(first[p] for p in PAGES[3:6])
    eight = sum(first.values())
    editor = row.get("save_ms", 0) + row.get("back_to_list_ms", 0)
    result = dict(
        ready=row["ready_ms"],
        three=three,
        eight=eight,
        save_and_list=editor,
        views_and_edit=eight + editor,
        plan=row["plan_ms"],
        plan_repeat=row["plan_warm_ms"],
        all_actions=eight + editor + row["plan_ms"],
        with_startup=row["ready_ms"] + eight + editor + row["plan_ms"],
    )
    if "force_ms" in row:
        result.update(
            dispatch=row["force_ms"],
            through_dispatch=result["all_actions"] + row["force_ms"],
            start_through_dispatch=result["with_startup"] + row["force_ms"],
        )
    return result


def routes(group, mode):
    dispatch = "force_ms" in group[0]
    pages = list(PAGES)
    if mode == "direct":
        pages.insert(0, pages.pop(5))
    result = {}
    for r in group:
        assert ("force_ms" in r) == dispatch
        if dispatch:
            assert r["core_plan"] == (r["rc"] != "3")
        assert list(r["pages"]) == pages
        assert all(page["bytes"] > 0 for page in r["pages"].values())
        assert r["core_views"] == (r["rc"] != "3")
        assert ("save_ms" in r) == (mode == "direct")
        if mode == "direct":
            assert r["core_editor"] == r["core_views"]
        assert r["summary"] == group[0]["summary"]
        assert (
            r["summary"]["already_arranged"],
            r["summary"]["excluded"],
            r["summary"]["newly_queueable"],
        ) == (100, 900, 0)
        assert r["summary"]["enabled_rotation_templates"] == (
            2 if mode == "direct" else 1
        )
    for version in "123":
        rows = [r for r in group if r["rc"] == version]

        def p(f):
            return percentiles((f(r) for r in rows), 6)

        totals = [steps(r) for r in rows]
        values = {
            k: percentiles((s[k] for s in totals), 6)
            for k in totals[0]
            if mode == "direct" or k not in ("save_and_list", "views_and_edit")
        }
        if mode == "direct":
            for k in ("save_ms", "back_to_list_ms"):
                values[k] = p(lambda r: r[k])
        first = {page: p(lambda r: r["pages"][page]["ms"]) for page in pages}
        warm = {
            page: percentiles((t for r in rows for t in r["warm_ms"][page]), 18)
            for page in pages
        }
        stages = {}
        for stage in (
            ["ready", "/templates", "views"]
            + (["editor"] if mode == "direct" else [])
            + (["planned"] if dispatch else [])
            + ["full"]
        ):
            snapshots = [r[stage] if stage in r else r["pages"][stage] for r in rows]
            assert all(s["rss"] >= s["pss"] > 0 for s in snapshots)
            stages[stage] = {
                metric + "_MiB": percentiles((s[metric] / 2**20 for s in snapshots), 6)
                for metric in ("rss", "pss", "peak_rss")
            }
            stages[stage]["cpu_ms"] = percentiles((s["cpu_ms"] for s in snapshots), 6)
        stats = dict(first_ms=first, warm_ms=warm, actions_ms=values, stages=stages)
        if mode == "sequence":
            stats["idle"] = {}
            for stage in (("full",) if dispatch else ("ready", "views", "full")):
                observation = rows[0]["idle_" + stage]
                assert observation["seconds"] >= 12
                stats["idle"][stage] = {
                    k: observation["delta"][k]
                    for k in (
                        "cpu_ms",
                        "voluntary",
                        "forced",
                        "read_bytes",
                        "write_bytes",
                    )
                }
        result["rc" + version] = stats
    compare = {}
    differences = {}
    comparisons = ["three", "eight", "all_actions", "with_startup"]
    if dispatch:
        comparisons.extend(["through_dispatch", "start_through_dispatch"])
    for k in comparisons:
        by_id = {(r["trial"], r["rc"]): steps(r)[k] for r in group}
        paired = [by_id[i, "3"] - by_id[i, "2"] for i in range(6)]
        compare[k] = sum(v < 0 for v in paired)
        differences[k] = round(median(paired), 3)
    if dispatch:
        result["rc3_minus_rc2_paired_median_ms"] = differences
    result["rc3_faster_than_rc2"] = compare
    return result


def suite(plan=False):
    test_count = 324 if plan else 323
    manifest_count = 308 if plan else 288
    versions, images = VERSIONS, IMAGES
    if plan:
        versions = (*VERSIONS[:2], "35eefd4921588d851afee4e2290b3b48622b203c")
        images = (*IMAGES[:2], "2b8574faa4cb6cc83d115b16afd8ae86dd2af6da3c00b077b43c03630763693b")
        activation = read("imports.json")["rc3"]
        assert not activation["run"]["core"] and activation["dispatch"]["core"]
        assert not {"app.main", "app.scheduler", "app.services.mailer",
                    "app.services.importer", "app.services.queue"} & set(activation["run"]["app"])
        assert "fastapi" not in activation["run"]["libraries"]
    logs = (ROOT / "tests.txt").read_text()
    assert (
        f"Ran {test_count} tests" in logs
        and "OK (skipped=1)" in logs
        and "PowerShell required" in logs
    )
    assert len([s for s in logs.splitlines() if s.startswith("test_")]) == test_count
    checks = lines("browser.jsonl")
    assert [s["engine"] for s in checks] == ["chromium", "webkit"]
    assert all(
        not s["page_errors"]
        and s.get("plan_without_dispatch", False) == plan
        and s["plan_clicked"]
        and s["write_and_views_without_dispatch"]
        for s in checks
    )
    ident = read("identity.json")
    assert (
        ident["image_id"] == "sha256:" + images[2]
        and ident["application"] == versions[2]
    )
    assert (
        ident["verified_digests"] == manifest_count and ident["equal_source_install_image"] == 86
    )
    records = lines("catalog.jsonl")
    assert len(records) == 74
    out = {"contention": contention()}
    assert records[0]["fixture"] == records[37]["fixture"]
    for platform, offset in [("linux", 0), ("docker", 37)]:
        meta = records[offset]
        assert meta["platform"] == platform
        ids = [meta["versions"][v]["id"] for v in "123"]
        assert ids == list(
            versions if platform == "linux" else ("sha256:" + h for h in images)
        )
        out[platform] = {}
        for mode, start in (("sequence", offset + 1), ("direct", offset + 19)):
            group = records[start : start + 18]
            assert [(s["trial"], s["rc"]) for s in group] == [
                (i, v) for i, order in enumerate(ORDER) for v in order
            ]
            assert all(r["platform"] == platform and r["mode"] == mode for r in group)
            assert all(("force_ms" in r) == plan for r in group)
            out[platform][mode] = routes(group, mode)
    return out


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true", help="Check RC3b through dispatch")
    args = parser.parse_args()
    if args.plan:
        ROOT = ROOT.with_name("plan")
    print(json.dumps(suite(args.plan), indent=2))
