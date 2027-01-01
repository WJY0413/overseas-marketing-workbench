"""Recalculate phase summaries from raw samples with Python stdlib only."""

import argparse
import json
from math import isfinite
from pathlib import Path
from statistics import median


def ranks(xs, size):
    values = sorted(xs)
    if len(values) != size or any(not isfinite(x) or x < 0 for x in values):
        raise ValueError("Invalid sample set")
    return [values[(len(values) * k - 1) // 100] for k in (50, 95)]


def audit(root):
    def data(name):
        return json.loads((root / (name + ".json")).read_text())

    out = {}
    for osname in ["linux", "docker"]:
        for phase in ["old", "new"]:
            name = phase + "-" + osname
            raw = data(name)
            rows = raw["runs"]
            ready = ranks([r["ready_ms"] for r in rows], 5)
            assert ready == raw["ready_p50_p95"]
            check = {}
            for path in raw["first_p50_p95"]:
                pages = [r["pages"][path] for r in rows]
                first = ranks([pg["first"] for pg in pages], 5)
                repeat = ranks([ms for pg in pages for ms in pg["samples"]], 50)
                assert (
                    first == raw["first_p50_p95"][path]
                    and repeat == raw["repeat_p50_p95"][path]
                )
                check[path] = [first, repeat]
            totals = ranks(
                [round(sum(x["first"] for x in r["pages"].values()), 1) for r in rows],
                5,
            )
            base = rows[0]
            assert base["idle_s"] == 12
            out[name] = {
                "ready": ready,
                "first_sum": totals,
                "requests": check,
                "idle_mib": [round(base["idle"][k] / 2**20, 2) for k in ["rss", "pss"]],
                "active_mib": [
                    round(base["active"][k] / 2**20, 2) for k in ["rss", "pss"]
                ],
                "peak_mib": round(
                    max(r["active"]["peak_rss"] for r in rows) / 2**20, 2
                ),
                "idle_cpu_ms": base["idle_delta"]["cpu_ms"],
                "threads": base["idle"]["threads"],
                "browser_mib": round(base["browser"]["open_pss"] / 2**20, 2)
                if "browser" in base
                else None,
            }
    for phase in ["old", "new"]:
        raw = data(phase + "large")
        assert raw["mail_threads"] == raw["cards"] == 10000
        cold = ranks(raw["cold_to_list_ms"], 20)
        switching = ranks(raw["switch_samples_ms"], 100)
        assert cold == raw["cold_p50_p95"] and switching == raw["switch_p50_p95"]
        assert raw["idle_60s_requests"] == 0
        out[phase + "large"] = {
            "cold": cold,
            "switch": switching,
            "idle_cpu_ms": raw["idle_60s_delta"]["cpu_ms"],
        }
    paired = data("final-abba")
    for phase in ["before", "after"]:
        pair = paired["pairs"]
        assert all(
            list(r) == (["before", "after"] if i % 2 == 0 else ["after", "before"])
            for i, r in enumerate(pair)
        )
        counters = {
            key: ranks([r[phase][key] for r in pair], 20)
            for key in ["ready", "checked"]
        }
        assert counters == paired[phase]
        out["paired-" + phase] = counters
        trace = data("trace-" + phase)["runs"]
        assert len(trace) == 3
        assert all(t["core_after_write"] == (phase == "before") for t in trace)
        for t in trace:
            spans = t["spans"]
            assert ("import:app.main" in spans["/crm"]) == (phase == "before")
            assert ("import:app.main" in spans["/templates"]) == (phase == "after")

        def mid(xs):
            return round(median(xs), 2)

        timing = {
            key: mid([t["spans"]["/crm"].get(key, 0) for t in trace])
            for key in [
                "wait_worker",
                "sqlite_execute",
                "template",
                "import:app.main",
                "dispatch_startup",
                "ASGI",
            ]
        }
        for field in ["first_write_ms", "first_templates_ms"]:
            timing[field] = mid([t[field] for t in trace])
        timing["checked_frame"] = mid([t["crm"]["checked_frame"] for t in trace])
        timing["response_to_checked_frame"] = mid(
            [t["crm"]["checked_frame"] - t["crm"]["responseEnd"] for t in trace]
        )
        timing["repeat_checked_frame"] = mid(
            [t["repeat"]["checked_frame"] for t in trace]
        )
        out["trace-" + phase] = timing
    for which in ["mail", "webkit"]:
        mail = data(which)
        assert mail["fetch_counts"]["body"] == mail["fetch_counts"]["file"] == 1
    modes = data("idle")
    assert (
        modes["manual"]["connections_final"] == 2
        and modes["idle"]["connections_final"] == 1
    )
    assert {
        r["engine"]
        for r in data("keyboard")
        if not r["page_errors"] and r["crm_nested_details"]
    } == {"chromium", "webkit"}
    inventory = (root / "tests.txt").read_text().splitlines()
    assert sum(line.startswith("PASS ") for line in inventory) == 317
    assert sum(line.startswith("SKIP ") for line in inventory) == 1
    concurrent = data("concurrent")
    assert ranks(concurrent["cold_to_list_ms"], 20) == concurrent["cold_p50_p95"]
    external = data("compare")
    assert (
        external["equal_http_responses"] == 10
        and external["equal_stable_company_columns"] == 23
    )
    assert (
        external["no_go_preserved"]
        and external["legacy_reopen"]
        and external["integrity"] == "ok"
    )
    assert external["contacts_drafts_events_activity"] == [0, 0, 0, 0] and external[
        "core_loaded"
    ] == [True, False]
    assert (
        data("upgrade")["restarts"] == 2 and len(data("upgrade")["unchanged_rows"]) == 8
    )
    gates = {
        "concurrent_observation": concurrent["cold_p50_p95"][1] <= 1500,
        "mail_50": data("mail")["click_sync50_ms"] <= 1000,
        "webkit_50": data("webkit")["click_sync50_ms"] <= 1000,
        "list_standalone": out["newlarge"]["cold"][1] <= 1500,
        "list_alternating": out["paired-after"]["checked"][1] <= 1500,
        "switch": out["newlarge"]["switch"][1] <= 100,
    }
    for host in ["linux", "docker"]:
        row = out["new-" + host]
        gates[host + "_idle"] = (
            row["idle_cpu_ms"] <= 20
            and row["threads"] == 1
            and row["idle_mib"][0] <= 70
            and row["idle_mib"][1] <= 65
        )
        gates[host + "_crm"] = row["requests"]["/crm?library=dealer"][0][1] <= 100
    out["targets"] = gates
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "results",
        nargs="?",
        type=Path,
        default=Path(__file__).with_name("results") / "cold",
    )
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run without Python -O")
    print(json.dumps(audit(args.results), indent=2))
