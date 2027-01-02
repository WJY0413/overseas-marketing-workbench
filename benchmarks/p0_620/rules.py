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


def one(bundle, seed):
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
            for key, path in [
                ("first", "/rules"),
                ("repeat", "/rules"),
                ("full", "/compliance"),
                ("hot", "/rules"),
            ]:
                start = monotonic_ns()
                status, _, data = request(h, path, cookie)
                elapsed = (monotonic_ns() - start) / 1e6
                assert status == 200 and (
                    path != "/rules" or b"Follow-up - No Reply" in data
                )
                result[key] = {
                    "ms": elapsed,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "core": active(),
                    **p.snap(),
                }
            assert result["first"]["core"] == (result["build"] == "620.2")
            assert result["full"]["core"]
            assert result["first"]["sha256"] == result["hot"]["sha256"]
            result["pair_ms"] = result["first"]["ms"] + result["full"]["ms"]
    return result


def run(paths):
    bundles = dict(zip("AB", (Path(x).resolve() for x in paths), strict=True))
    old = Measured(bundles["A"])
    assert old.info["CFBundleVersion"] == "620.2"
    assert Measured(bundles["B"]).info["CFBundleVersion"] == "620.3"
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
        for label in ORDER:
            print(json.dumps({"label": label, **one(bundles[label], seed)}), flush=True)


def summarize(path):
    meta, *rows = map(json.loads, Path(path).read_text().splitlines())
    assert "".join(row["label"] for row in rows) == meta["order"] == ORDER
    assert len({r[k]["sha256"] for r in rows for k in ("first", "repeat", "hot")}) == 1
    assert len({r["full"]["sha256"] for r in rows}) == 1
    for label in "AB":
        selected = [r for r in rows if r["label"] == label]
        print(selected[0]["build"], len(selected), "median max")

        def report(name, values):
            print(name, round(median(values), 3), round(max(values), 3))

        for key in ("first", "repeat", "full", "hot"):
            report(key + "_ms", [row[key]["ms"] for row in selected])
        report("first_plus_full_ms", [row["pair_ms"] for row in selected])
        for stage in ("first", "full"):
            report(
                stage + "_cpu_ms",
                [
                    (row[stage]["cpu_s"] - row["before"]["cpu_s"]) * 1000
                    for row in selected
                ],
            )
            for field in ("rss", "pss"):
                report(
                    stage + "_" + field + "_MiB",
                    [row[stage][field] / 2**20 for row in selected],
                )


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "--summary":
        summarize(sys.argv[2])
    else:
        run(sys.argv[1:])
