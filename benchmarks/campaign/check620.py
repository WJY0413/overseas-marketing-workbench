"""Recompute evidence from redacted synthetic records, no Workbench import or network."""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import check
from cost import percentiles, summarize


def load(folder, name):
    return [json.loads(l) for l in (folder / name).read_text().splitlines()]


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def campaign(folder):
    results = {}
    for build in ("610.9", "620.2"):
        raw = json.loads((folder / f"{build}-raw.json").read_text())
        for name in ("audit.json", "events.jsonl", "timing.csv"):
            assert digest(folder / f"{build}-{name}") == raw[name]
        check(build, folder)
        report = json.loads((folder / f"{build}-audit.json").read_text())
        assert report["total"] == report["unique_to"] == report["unique_openings"] == 1000
        assert all(report[k] == 0 for k in ("duplicate", "missing", "external", "failed_audits",
                                              "delayed", "reordered", "diff_strict_abcd"))
        events = load(folder, f"{build}-events.jsonl")
        assert next(i["storage"] for i in events if i["event"] == "blobs") == [[1, 77759]]
        assert next(dict(i["events"]) for i in events if i["event"] == "finished")["send_attempt_started"] == 1000
        assert any(i["event"] == "headless_core" for i in events)
        data = summarize(folder / f"{build}-events.jsonl")
        assert data["web_kit_ms"] is None and data["host"] is None
        data["free_3s_mib"] = round(data["peak_rss_mib"] - data["service_rss_pss_mib"]["idle3"][0], 2)
        results[build] = dict(measures=data, raw=raw)
        print(build, json.dumps(data, ensure_ascii=False))
    for k in ("seed.db", "roster.json", "audit.json", "timing.csv"):
        assert results["610.9"]["raw"][k] == results["620.2"]["raw"][k]


def probes(folder):
    agent = json.loads((folder / "agent.json").read_text())
    assert agent["linux_no_inet"] and agent["mcp_and_hermes_same_result"] and agent["attached_same_owner"]
    print("agent warm ms", percentiles(agent["warm_ms"]))
    submit = load(folder, "submit.jsonl")[1:]
    assert len({r["approvals"] for r in submit}) == 1
    assert [r["version"] for r in submit] == ["6.1.0", "6.20", "6.20", "6.1.0"] * 2
    for ver in ("6.1.0", "6.20"):
        print("submit only", ver, percentiles([r["ms"] for r in submit if r["version"] == ver]))
    for name in ("contended", "quiet"):
        rows = load(folder, name+".jsonl")
        expected = ["610.9", "620.2", "620.2", "610.9"] * 2
        assert [r["build"] for r in rows] == (expected[:-1] if name == "contended" else expected)
        assert len({r["plan_sha256"] for r in rows}) == 1
        for build in ("610.9", "620.2"):
            items = [r for r in rows if r["build"] == build]
            for key in ("cold", "second", "activated"):
                print(name, build, key, "ms", percentiles([r[key]["ms"] for r in items]),
                      "rss MiB", percentiles([round(r[key]["rss"]/2**20, 2) for r in items]))
            print(name, build, "activation ms", percentiles([r["activate_ms"] for r in items]))
            print(name, build, "sum cold + activate ms",
                  percentiles([r["cold"]["ms"] + r["activate_ms"] for r in items]))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    folder = Path(__file__).resolve().parents[1] / "results/620"
    campaign(folder)
    probes(folder)
