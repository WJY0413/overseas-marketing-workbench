"""Run ABBA BAAB on two staged Linux resource bundles, with a single synthetic seed."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic_ns

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "benchmarks")]
from campaign.cold_plan import Measured
from measure import SEED

from scripts.test_native610 import login, request

BOOT = """
import sys
def offline(event,args):
    if event in ('socket.connect','socket.getaddrinfo','smtplib.connect','socket.sendto','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(offline)
sys.path[:0]=sys.argv[1:3]
"""
ORDER = "ABBABAAB"


ORDERS = ["rules-compliance", "compliance-rules"]


def one(bundle, seed, order):
    p = Measured(bundle)
    result = {"build": p.info["CFBundleVersion"]}
    with TemporaryDirectory(dir="/tmp") as temp:
        profile = Path(temp)
        (profile / ".native-profile").write_text("Workbench Native 6.1.0\n")
        (profile / "data").mkdir()
        shutil.copyfile(seed, profile / "data/workbench.db")
        code = (
            BOOT + "import native_host\nnative_host.run(native_host.Path(sys.argv[3]))"
        )
        with p.session(
            profile, ["-c", code, p.program, p.resources / "packages", profile]
        ) as h:
            cookie = login(h)

            def active():
                return json.loads(request(h, "/health", cookie)[2])["core"]

            assert not active()
            result["before"] = p.snap()
            result["order"] = order
            for key in [*order.split("-"), "full", "hot_rules", "hot_compliance"]:
                path = "/api/sync/bd-database/status" if key == "full" else "/" + key.removeprefix("hot_")
                start = monotonic_ns()
                status, _, data = request(h, path, cookie)
                elapsed = (monotonic_ns() - start) / 1e6
                assert status == 200 and (path != "/rules" or b"Follow-up - No Reply" in data)
                result[key] = {
                    "ms": elapsed,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "core": active(),
                    **p.snap(),
                }
            assert result["compliance"]["core"] == (result["build"] == "620.3")
            assert result["full"]["core"]
            for page in ["rules", "compliance"]:
                assert result[page]["sha256"] == result["hot_" + page]["sha256"], page
            result["pair_ms"] = result["rules"]["ms"] + result["compliance"]["ms"]
            result["total_ms"] = result["pair_ms"] + result["full"]["ms"]
    return result


def run(paths):
    bundles = dict(zip("AB", (Path(x).resolve() for x in paths), strict=True))
    old = Measured(bundles["A"])
    assert old.info["CFBundleVersion"] == "620.3"
    assert Measured(bundles["B"]).info["CFBundleVersion"] == "630.1"
    with TemporaryDirectory() as temp:
        subprocess.run(
            old.flags + ["-c", BOOT + SEED, old.program, old.resources / "packages"],
            cwd=temp,
            env={
                "HOME": temp,
                "PATH": "/usr/bin:/bin",
                "WORKBENCH_DATA_DIR": temp,
                "DRY_RUN_EMAIL": "true",
                "BOUNCE_SCAN_ENABLED": "false",
            },
            check=True,
        )
        seed = Path(temp) / "workbench.db"
        print(
            json.dumps(
                {
                    "order": ORDER,
                    "platform": platform.platform(),
                    "python": platform.python_version(),
                    "cpu": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                    "memory": Path("/sys/fs/cgroup/memory.max").read_text().strip(),
                    "seed_sha256": hashlib.sha256(seed.read_bytes()).hexdigest(),
                }
            ),
            flush=True,
        )
        for i, label in enumerate(ORDER):
            for order in ORDERS[::1 if i%2==0 else -1]:
                print(json.dumps({"label": label, **one(bundles[label], seed, order)}), flush=True)


def summarize(path):
    meta, *rows = map(json.loads, Path(path).read_text().splitlines())
    for order in ORDERS:
        runs = [r for r in rows if r["order"] == order]
        assert "".join(r["label"] for r in runs) == meta["order"] == ORDER
        for label in "AB":
            selected = [r for r in runs if r["label"] == label]
            print(order, selected[0]["build"], len(selected), "median max")
            def report(name, values):
                print(name, round(median(values), 3), round(max(values), 3))
            for key in ("rules", "compliance", "full", "hot_rules", "hot_compliance"):
                report(key + "_ms", [row[key]["ms"] for row in selected])
            for key in ("pair_ms", "total_ms"):
                report(key, [row[key] for row in selected])
            for stage in (order.split("-")[1], "full"):
                report(stage + "_cpu_ms", [(r[stage]["cpu_s"] - r["before"]["cpu_s"])*1000 for r in selected])
                for field in ("rss", "pss"):
                    report(stage + "_" + field + "_MiB", [r[stage][field]/2**20 for r in selected])


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "--summary":
        summarize(sys.argv[2])
    else:
        run(sys.argv[1:])
