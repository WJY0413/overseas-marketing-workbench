"""Recompute the two-version PLAN comparison offline, without Workbench or browsers."""

import hashlib
import json
from pathlib import Path

from catalog_report import percentiles

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "results/live-contention"
HISTORY = ROOT / "results/plan/contention.json"
KEYS = ["before", "after"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stats(raw, key):
    rows = [pair[key] for pair in raw["pairs"]]
    assert len(rows) == 20
    for row in rows:
        assert 0 < row["ready"] < row["checked"]
        assert row["worker_cpu_ms"] > 0 and row["service_cpu_ms"] > 0
        ttfb, response, dom, load = row["navigation"]
        assert 0 < ttfb <= response <= dom <= load
        assert row["browser"][2] > 0
        for process in ("service", "browser"):
            assert row[process][0] >= row[process][1] > 0

    def p(fn):
        return percentiles([fn(row) for row in rows], 20)

    values = {k: percentiles([row[k] for row in rows], 20) for k in raw[key]}
    assert values == raw[key]
    over = [i for i, r in enumerate(rows, 1) if r["checked"] > 1500]
    rank = sorted(range(20), key=lambda i: rows[i]["checked"])[18]
    sample = rows[rank]
    values.update(
        n=20,
        over_1500=len(over),
        over_pairs=over,
        p95_met=values["checked"][1] <= 1500,
        ready_to_check_ms=p(lambda x: x["checked"] - x["ready"]),
        ttfb_ms=p(lambda x: x["navigation"][0]),
        navigation_to_load_ms=p(lambda x: x["navigation"][3]),
        worker_cpu_per_elapsed=p(lambda x: x["worker_cpu_ms"] / x["checked"]),
        browser_processes=p(lambda x: x["browser"][2]),
        rank19={
            "pair": rank + 1,
            "ready": sample["ready"],
            "load": sample["navigation"][3],
            "after_ready": round(sample["checked"] - sample["ready"], 3),
            "residual": round(
                sample["checked"] - sample["ready"] - sample["navigation"][3], 3
            ),
            "checked": sample["checked"],
        },
    )
    for proc in ("service", "browser"):
        for index, metric in enumerate(("rss", "pss")):
            values[f"{proc}_{metric}_MiB"] = percentiles(
                [r[proc][index] / 2**20 for r in rows], 20
            )
    return values


def report():
    design = json.loads((DATA / "design.json").read_text())
    raw = json.loads((DATA / "contention.json").read_text())
    old = json.loads(HISTORY.read_text())
    journal = [
        json.loads(line) for line in (DATA / "journal.jsonl").read_text().splitlines()
    ]
    assert (
        design["pairs"] == 20
        and design["limit_ms"] == 1500
        and design["rank"] == [10, 19]
    )
    assert (
        design["order"]
        == [KEYS, KEYS[::-1]] * 10
        == [list(pair) for pair in raw["pairs"]]
    )
    for name, expected in design["inputs"].items():
        assert digest(ROOT / name) == expected
    for key, folder in zip(KEYS, ("plan", "live"), strict=True):
        ref = json.loads((ROOT / "results" / folder / "identity.json").read_text())
        program = design["programs"][key]
        assert program["application"] == ref["application"]
        assert program["sha256"] == ref["program_manifest_sha256"]
    assert raw["cpu_max"] == design["cgroup"]["cpu.max"] == old["cpu_max"]
    assert raw["machine"] == old["machine"] == design["machine"]
    assert raw["chromium"] == journal[0]["chromium"] == old["chromium"]
    assert (
        len(journal) == 82
        and journal[0]["event"] == "seed"
        and journal[-1]["event"] == "final"
    )
    assert journal[-1]["since_start_s"] < design["load_timeout_s"]
    for marker in (journal[0], journal[-1]):
        assert marker["cards"] == marker["headers"] == marker["unread"] == 10000
    assert journal[0]["db_sha256"] == journal[-1]["db_sha256"]
    lines = (DATA / "run.txt").read_text().splitlines()
    assert len(lines) == 20
    diff = []
    for i, pair in enumerate(raw["pairs"]):
        assert [int(v) for v in lines[i].split()] == [
            i + 1,
            *[round(pair[k]["checked"]) for k in KEYS],
        ]
        diff.append(round(pair["after"]["checked"] - pair["before"]["checked"], 3))
        for j, key in enumerate(pair):
            n = 2 * i + j
            a, b = journal[1 + 2 * n : 3 + 2 * n]
            assert (
                a["index"] == b["index"] == n + 1
                and a["version"] == b["version"] == key
            )
            assert (
                a["event"] == "start"
                and b["event"] == "finish"
                and b["record"] == pair[key]
            )
    prior = stats(old, "rc3")
    assert prior["checked"][1] == 2066.515 and prior["over_1500"] == 6
    return {
        "raw_sha256": digest(DATA / "contention.json"),
        "design_sha256": digest(DATA / "design.json"),
        "db_sha256": journal[0]["db_sha256"],
        "failed": 0,
        "censored": 0,
        "attempts": 40,
        "historical_rc3b": prior,
        "rc3b": stats(raw, "before"),
        "rc3c": stats(raw, "after"),
        "rc3c_minus_rc3b_ms": diff,
        "rc3c_faster": sum(d < 0 for d in diff),
    }


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    print(json.dumps(report(), indent=2))
