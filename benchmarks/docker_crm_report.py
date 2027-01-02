"""Offline check of the frozen Docker CRM samples. No engines or app imports."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from catalog_report import percentiles

HERE = Path(__file__).resolve().parent
DATA = HERE / "results/docker-crm"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_lines(name):
    return [json.loads(line) for line in (DATA / name).read_text().splitlines()]


def check_design():
    d = json.loads((DATA / "design.json").read_text())
    assert d["parent"] == "0a3f0970aac6d1bbcedaa186bede4c9e6239310e"
    assert d["order"] == {"webkit": ["cb", "bc"] * 10, "chromium": ["bc", "cb"] * 10}
    assert (
        d["threshold_ms"] is None
        and d["n_per_cell"] == 20
        and d["nearest_ranks"] == [10, 19]
    )
    assert (
        d["fixture"]
        == "6a7d93c05f8a188b4db40159abb2b5ad76a7d398f07076fc0364e7dbe613dc38"
    )
    assert (
        d["worker_sha256"]
        == "d8c161c32c4fd582befdc8fdabaec8e5bb0da2f5ffb6769bd64f6c1b717b3fbb"
    )
    assert d["viewport"] == [1280, 800]
    for name, value in d["hashes"].items():
        assert digest(HERE / name) == value, name
    for key, folder in (("b", "plan"), ("c", "live-docker")):
        ref = json.loads((HERE / "results" / folder / "identity.json").read_text())
        image = d["images"][key]
        assert (
            image["id"] == ref["image_id"]
            and image["application"] == ref["application"]
        )
        assert (
            image["sha256"] == ref["docker_save_sha256"]
            and image["platform"] == "linux/amd64"
        )
    return d


def check_row(row, design):
    assert row["image"] == design["images"][row["rc"]]["id"]
    assert row["fixture"] == design["fixture"]
    assert row["version"] == design["engines"][row["engine"]]
    assert row["health"] == {"status": "ok", "core": False, "version": "6.1.0"}
    assert not row["errors"] and "passive" not in row
    req = row["requests"]
    assert req[0] == {"path": "/crm", "status": 200, "navigation": True}
    assert all(not x["navigation"] and x["status"] == 200 for x in req[1:])
    assert sorted(x["path"] for x in req[1:]) == [
        "/static/styles.css",
        "/static/workbench.png",
    ]
    assert row["crm_checked_ms"] > 0


def stats(rows):
    assert len(rows) == 20 and [x["pair"] for x in rows] == list(range(1, 21))
    values = [x["crm_checked_ms"] for x in rows]
    p50, p95 = percentiles(values, 20)
    order = sorted(rows, key=lambda x: x["crm_checked_ms"])
    return {
        "n": len(rows),
        "failed": 0,
        "censored": 0,
        "p50_ms": p50,
        "p95_ms": p95,
        "max_ms": max(values),
        "p95_pair": order[18]["pair"],
        "p95_index": order[18]["index"],
        "max_pair": order[-1]["pair"],
        "samples_ms": values,
    }


def report():
    d = check_design()
    rows, events = read_lines("samples.jsonl"), read_lines("attempts.jsonl")
    run = (DATA / "run.txt").read_text().splitlines()
    schedule = [
        (engine, pair, rc)
        for engine in ("webkit", "chromium")
        for pair, order in enumerate(d["order"][engine], 1)
        for rc in order
    ]
    assert len(rows) == len(run) == len(schedule) == 80 and len(events) == 160, (
        "Incomplete run"
    )
    last = datetime.fromisoformat(d["utc"])
    for i, (engine, pair, rc) in enumerate(schedule):
        sample = rows[i]
        start, finish = events[2 * i : 2 * i + 2]
        for entry in (start, finish, sample):
            assert (entry["index"], entry["engine"], entry["pair"], entry["rc"]) == (
                i + 1,
                engine,
                pair,
                rc,
            )
        assert start["event"] == "start" and finish["event"] == "finish"
        assert (
            last
            <= datetime.fromisoformat(start["utc"])
            <= datetime.fromisoformat(finish["utc"])
        )
        last = datetime.fromisoformat(finish["utc"])
        check_row(sample, d)
        value = sample["crm_checked_ms"]
        assert finish["wall_ms"] >= value == finish["crm_checked_ms"]
        assert run[i].split() == list(map(str, (i + 1, engine, pair, rc, value)))
    summary = {
        "attempts": len(rows),
        "failed": 0,
        "censored": 0,
        "threshold_ms": None,
        "sha256": {
            name: digest(DATA / name)
            for name in (
                "design.json",
                "samples.jsonl",
                "attempts.jsonl",
                "run.txt",
                "engines.txt",
            )
        },
    }
    for engine in ("webkit", "chromium"):
        b, c = [
            stats([r for r in rows if r["engine"] == engine and r["rc"] == rc])
            for rc in "bc"
        ]
        shifts = [
            round(y - x, 3)
            for x, y in zip(b["samples_ms"], c["samples_ms"], strict=True)
        ]
        summary[engine] = {
            "rc3b": b,
            "rc3c": c,
            "c_minus_b_ms": shifts,
            "c_faster_pairs": sum(t < 0 for t in shifts),
            "p50_change_ms": round(c["p50_ms"] - b["p50_ms"], 3),
            "p95_change_ms": round(c["p95_ms"] - b["p95_ms"], 3),
        }
    return summary


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    print(json.dumps(report(), indent=2))
