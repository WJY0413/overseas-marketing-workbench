"""No network or project imports. Recompute nearest ranks and cross-check sample counts."""

import json
import math
from pathlib import Path

ROOT = Path(__file__).with_name("results") / "checkpoint"


def read(name):
    return json.loads((ROOT / (name + ".json")).read_text())


def ranks(values, n):
    values = sorted(values)
    assert len(values) == n and all(math.isfinite(x) and x >= 0 for x in values)
    return [round(values[math.ceil(n * q) - 1], 3) for q in (0.5, 0.95)]


def rows(data, n):
    assert len(data) == n
    for i, pair in enumerate(data):
        assert list(pair) == (
            ["before", "after"] if i % 2 == 0 else ["after", "before"]
        )
    return {
        version: [pair[version] for pair in data] for version in ["before", "after"]
    }


def browser(name):
    raw = read(name)
    groups = rows(raw["pairs"], 20)
    out = {}
    for version, group in groups.items():
        for x in group:
            assert 0 < x["ready"] <= x["checked"]
            assert x["worker_cpu_ms"] > 0 and x["browser"][2] > 0
            assert (
                x["browser"][0] >= x["browser"][1] > 0
                and x["service"][0] >= x["service"][1] > 0
            )
        report = {
            key: ranks([x[key] for x in group], 20)
            for key in ("ready", "checked", "service_cpu_ms", "worker_cpu_ms")
        }
        for key in report:
            assert report[key] == raw[version][key]
        report["above_1500"] = sum(x["checked"] > 1500 for x in group)
        report["load_worker_cpu_per_elapsed"] = ranks(
            [x["worker_cpu_ms"] / x["checked"] for x in group], 20
        )
        report["ready_to_checked"] = ranks(
            [x["checked"] - x["ready"] for x in group], 20
        )
        for index, key in enumerate(
            ["ttfb", "responseEnd", "DOMContentLoaded", "load"]
        ):
            report[key] = ranks([x["navigation"][index] for x in group], 20)
        report["other_elapsed"] = ranks(
            [max(0, x["checked"] - x["ready"] - x["navigation"][3]) for x in group], 20
        )
        for unit in ("service", "browser"):
            for index, key in enumerate(("rss", "pss")):
                report[unit + "_" + key + "_MiB"] = ranks(
                    [x[unit][index] / 2**20 for x in group], 20
                )
        report["met_target_and_missed"] = {}
        for key, met in (("met", True), ("missed", False)):
            part = [x for x in group if (x["checked"] <= 1500) == met]
            if part:
                report["met_target_and_missed"][key] = {
                    "n": len(part),
                    "ready_ms": ranks([x["ready"] for x in part], len(part)),
                    "service_cpu_ms": ranks(
                        [x["service_cpu_ms"] for x in part], len(part)
                    ),
                    "ready_to_checked_ms": ranks(
                        [x["checked"] - x["ready"] for x in part], len(part)
                    ),
                }
        out[version] = report
    out["faster_pairs"] = sum(
        p["after"]["checked"] < p["before"]["checked"] for p in raw["pairs"]
    )
    return out


def containers(name):
    raw = read(name)
    results = {}
    for mode in ["sequence", "direct"]:
        results[mode] = {}
        for version, group in rows(raw[mode], 5).items():
            order = [
                "/",
                "/inbox",
                "/address-book",
                "/crm?library=dealer",
                "/send-records",
                "/templates",
                "/settings",
                "/planner",
            ]
            if mode == "direct":
                order.remove("/templates")
                order.insert(0, "/templates")
            for s in group:
                assert list(s["path"]) == order and len(s["repeat_ms"]) == 3
                assert len(s["path"]) == 8 and all(
                    v["bytes"] > 0 for v in s["path"].values()
                )
                assert (
                    round(sum(v["ms"] for v in s["path"].values()), 3) == s["total_ms"]
                )
                assert (next(iter(s["path"])) == "/templates") == (mode == "direct")
            item = {
                "crm_records_templates_first_ms": ranks(
                    [
                        sum(
                            s["path"][endpoint]["ms"]
                            for endpoint in (
                                "/crm?library=dealer",
                                "/send-records",
                                "/templates",
                            )
                        )
                        for s in group
                    ],
                    5,
                ),
                "all_first_ms": ranks([s["total_ms"] for s in group], 5),
                "startup_plus_first_ms": ranks(
                    [s["ready_ms"] + s["total_ms"] for s in group], 5
                ),
                "crm_first_ms": ranks(
                    [s["path"]["/crm?library=dealer"]["ms"] for s in group], 5
                ),
                "ready_ms": ranks([s["ready_ms"] for s in group], 5),
                "templates_first_ms": ranks(
                    [s["path"]["/templates"]["ms"] for s in group], 5
                ),
                "templates_repeat_ms": ranks(
                    [v for s in group for v in s["repeat_ms"]], 15
                ),
            }
            for phase in (
                "ready",
                "/crm?library=dealer",
                "/templates",
                "full",
                "settled",
            ):
                stats = [s[phase] if phase in s else s["path"][phase] for s in group]
                item[phase] = {
                    k + "_MiB": ranks([s[k] / 2**20 for s in stats], 5)
                    for k in ("rss", "pss")
                }
            results[mode][version] = item
        results[mode]["faster_all_first_pairs"] = sum(
            t["after"]["total_ms"] < t["before"]["total_ms"] for t in raw[mode]
        )
    assert len(raw["trace"]) == 1
    return results


def audit():
    ident = read("identity")
    assert ident["candidate"] == "7bc17bd15709fff14089ede4d91dc41891b0c588"
    assert ident["application"] == "cbd50b2a4973de09966a77ff020f5ba5a29e1bf4"
    assert [i["id"] for i in read("docker")["images"]] == [
        "sha256:0cb51f5689783dbca7fe682667fdfe348c26be5ff73781227ce70c37c82fea7d",
        ident["image_id"],
    ]
    # First capture predates the optional reduced-ranges switch.
    assert not read("docker").get("reduced_ranges_in_after", False)
    for key in ("machine", "cpu_max", "chromium"):
        assert read("initial")[key] == read("assets")[key]
    assert all(i["id"] == ident["image_id"] for i in read("ranges")["images"])
    assert read("ranges")["reduced_ranges_in_after"]
    assert (
        ident["equal_source_install_image"] == 82 and ident["verified_digests"] == 265
    )
    report = {k: browser(k) for k in ("initial", "assets")}
    report.update({k: containers(k) for k in ("docker", "ranges")})
    report["same_rc2_combined"] = ranks(
        [t["after"]["checked"] for t in read("initial")["pairs"]]
        + [t["before"]["checked"] for t in read("assets")["pairs"]],
        40,
    )
    report["same_rc2_missed"] = (
        report["initial"]["after"]["above_1500"]
        + report["assets"]["before"]["above_1500"]
    )
    report["meets_1500_ms_p95"] = {
        name: report[name][side]["checked"][1] <= 1500
        for name, side in [("initial", "after"), ("assets", "before")]
    }
    return report


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    print(json.dumps(audit(), indent=2))
