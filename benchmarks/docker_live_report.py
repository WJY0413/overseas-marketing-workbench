"""Offline, matched sequence only. Standard library. Run with assertions enabled."""

import json
from pathlib import Path

from catalog_report import PAGES, percentiles, steps
from docker_live import DATA, IMAGES, ORDERS, RESULTS, identity, verify


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def metrics(rows):
    assert len(rows) == 6 and [r["trial"] for r in rows] == list(range(6))
    for r in rows:
        assert (
            r["mode"] == "sequence" and r["platform"] == "docker" and "save_ms" not in r
        )
        assert tuple(r["pages"]) == PAGES and all(
            p["bytes"] > 0 for p in r["pages"].values()
        )
        assert not r["core_plan"] and not r["core_views"] and r["force_ms"] > 0
        assert r["summary"] == rows[0]["summary"]
        assert tuple(
            r["summary"][field]
            for field in (
                "already_arranged",
                "excluded",
                "newly_queueable",
                "enabled_rotation_templates",
            )
        ) == (100, 900, 0, 1)
        assert ("idle_full" in r) == (r["trial"] == 0)
    assert rows[0]["idle_full"]["seconds"] >= 12
    crm = PAGES[3]
    totals = [steps(r) for r in rows]
    values = {
        k: percentiles([x[k] for x in totals], 6)
        for k in (
            "ready",
            "eight",
            "plan",
            "all_actions",
            "dispatch",
            "through_dispatch",
            "start_through_dispatch",
        )
    }
    values["crm_first"] = percentiles([r["pages"][crm]["ms"] for r in rows], 6)
    values["crm_warm"] = percentiles([t for r in rows for t in r["warm_ms"][crm]], 18)
    stages = {}
    for stage in ("ready", "views", "planned", "full"):
        assert all(r[stage]["rss"] >= r[stage]["pss"] > 0 for r in rows)
        stages[stage] = {
            k: percentiles([r[stage][k] / 2**20 for r in rows], 6)
            for k in ("rss", "pss", "peak_rss")
        }
    return {"ms": values, "MiB": stages, "idle_full": rows[0]["idle_full"]}


def browser(fixture):
    rows = read(DATA / "page.jsonl")
    assert [(r["engine"], r["rc"]) for r in rows] == [
        ("chromium", "b"),
        ("chromium", "c"),
        ("webkit", "c"),
        ("webkit", "b"),
    ]
    out = []
    for r in rows:
        assert r["fixture"] == fixture and r["image"] == IMAGES[r["rc"]]
        assert r["health"] == {"status": "ok", "core": False, "version": "6.1.0"}
        assert not r["errors"] and r["crm_checked_ms"] > 0
        requests = r["requests"]
        assert requests[0] == {"path": "/crm", "navigation": True, "status": 200}
        assert all(
            v.get("status") == 200
            or ("status" not in v and v["path"] == "/inbox/changes")
            for v in requests
        )
        tree = list(r["crm_tree"].values())
        assert tree and all(x["rss"] >= x["pss"] > 0 for x in tree)
        if r["engine"] == "webkit":
            assert {"MiniBrowser", "WPEWebProcess", "WPENetworkProcess"} <= {
                x["name"] for x in tree
            }
        entry = {k: r[k] for k in ("rc", "engine", "version", "crm_checked_ms")}
        entry["processes"] = len(tree)
        entry["crm_MiB"] = {
            k: round(sum(x[k] for x in tree) / 2**20, 3) for k in ("rss", "pss")
        }
        if r["rc"] == "c":
            obs = r["passive"]
            assert obs["rearmed"] and obs["sessions"] == 1 and obs["navigations"] == 0
            assert (
                obs["state"]["confirmed"] and obs["state"]["snapshot"] == obs["final"]
            )
            assert obs["final"] == {"valid": True, "rows": 50, "unread": 50}
            assert obs["fetches"] == ["headers", "flags"]
            assert [v["navigation"] for v in requests if v["path"] == "/inbox"] == [
                True,
                False,
            ]
            assert any(
                v["path"] == "/inbox/changes" and v.get("status") == 200
                for v in requests
            )
            entry["passive_ms"] = obs["elapsed_ms"]
            entry["within_1s"] = 0 < obs["elapsed_ms"] <= 1000
        out.append(entry)
    return out


def report():
    meta, *rows = read(DATA / "catalog.jsonl")
    assert len(rows) == 12 and meta["order"] == ORDERS == [
        "bc",
        "cb",
        "bc",
        "cb",
        "cb",
        "bc",
    ]
    assert meta["worker_sha256"] == verify.digest(
        Path(__file__).with_name("catalog_bench.py")
    )
    assert [r["rc"] for r in rows] == list("".join(ORDERS))
    assert {k: v["id"] for k, v in meta["versions"].items()} == IMAGES
    assert {v["python"] for v in meta["versions"].values()} == {"3.12.16"}
    assert all(r["summary"] == rows[0]["summary"] for r in rows)
    historical = read(RESULTS / "plan/catalog.jsonl")
    assert identity("plan")["image_id"] == IMAGES["b"]
    assert identity("live-docker")["image_id"] == IMAGES["c"]
    old = [
        r
        for r in historical
        if r["platform"] == "docker" and r.get("mode") == "sequence" and r["rc"] == "3"
    ]
    current = {k: [r for r in rows if r["rc"] == k] for k in IMAGES}
    shifts = {}
    for key in ("crm_first", "through_dispatch"):

        def cost(r, key=key):
            return r["pages"][PAGES[3]]["ms"] if key == "crm_first" else steps(r)[key]

        shifts[key] = [
            round(cost(c) - cost(b), 3) for b, c in zip(*current.values(), strict=True)
        ]
    return {
        "raw_sha256": verify.digest(DATA / "catalog.jsonl"),
        "browser_raw_sha256": verify.digest(DATA / "page.jsonl"),
        "browser": browser(meta["fixture"]),
        "historical_b": metrics(old),
        "matched": {k: metrics(rs) for k, rs in current.items()},
        "paired_c_minus_b_ms": shifts,
    }


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    print(json.dumps(report(), indent=2))
