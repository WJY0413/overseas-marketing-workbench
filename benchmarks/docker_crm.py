"""Paired first navigation using the RC3c Docker smoke fixture. No mail push."""

import argparse
import asyncio
import base64
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import sys
import traceback
import zlib
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns

import docker_live_page as page
from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
DATA = HERE / "results"
ORDER = {"webkit": ["cb", "bc"] * 10, "chromium": ["bc", "cb"] * 10}
SOURCE = {
    "b": "35eefd4921588d851afee4e2290b3b48622b203c",
    "c": "7000a15e161f81d97206bcac4ead3bba32348328",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def now():
    return datetime.now(UTC).isoformat()


def capture(args, packet):
    raw = zlib.decompress(base64.b64decode(packet))
    prior = [
        json.loads(line)
        for line in (DATA / "live-docker/page.jsonl").read_text().splitlines()
    ]
    assert len(prior) == 4 and all(r["fixture"] == sha(raw) for r in prior)
    engines = {r["engine"]: r["version"] for r in prior}
    assert (
        sha(raw) == "6a7d93c05f8a188b4db40159abb2b5ad76a7d398f07076fc0364e7dbe613dc38"
    )
    assert (
        sha(page.WORKER.encode())
        == "d8c161c32c4fd582befdc8fdabaec8e5bb0da2f5ffb6769bd64f6c1b717b3fbb"
    )
    images = {}
    for key, folder in [("b", "plan"), ("c", "live-docker")]:
        ref = json.loads((DATA / folder / "identity.json").read_text())
        (image,) = json.loads(
            subprocess.check_output(["docker", "image", "inspect", page.IMAGES[key]])
        )
        assert image["Id"] == ref["image_id"] == page.IMAGES[key]
        assert (
            ref["application"] == SOURCE[key]
            and image["RootFS"]["Layers"] == ref["image_layers"]
        )
        assert (
            image["Os"] + "/" + image["Architecture"]
            == ref["platform"]
            == "linux/amd64"
        )
        archive = Path("/workspace") / (
            "Workbench-6.1.0-"
            + folder.replace("live-docker", "live")
            + "-"
            + SOURCE[key][:7]
            + "-linux-amd64.tar"
        )
        with archive.open("rb") as f:
            assert (
                hashlib.file_digest(f, "sha256").hexdigest()
                == ref["docker_save_sha256"]
            )
        images[key] = {
            "application": SOURCE[key],
            "id": image["Id"],
            "platform": ref["platform"],
            "tar": str(archive),
            "sha256": ref["docker_save_sha256"],
        }
    return {
        "utc": now(),
        "command": sys.argv,
        "parent": "0a3f0970aac6d1bbcedaa186bede4c9e6239310e",
        "smoke_evidence": "7ed6344c98beff1db7258fe38a5c67aff2565857",
        "images": images,
        "packet": str(args.packet.resolve()),
        "fixture": sha(raw),
        "sqlite_bytes": len(raw),
        "worker_sha256": sha(page.WORKER.encode()),
        "docker_command_prefix": page.OPTIONS,
        "hashes": {
            f: sha((HERE / f).read_bytes())
            for f in (
                "docker_crm.py",
                "docker_live_page.py",
                "docker_live.py",
                "receive50.py",
                "mail_flow.py",
                "results/live-docker/page.jsonl",
            )
        },
        "order": ORDER,
        "engines": engines,
        "n_per_cell": 20,
        "nearest_ranks": [10, 19],
        "threshold_ms": None,
        "fresh": ["container", "service", "browser", "context", "page"],
        "viewport": [1280, 800],
        "timer": "goto Dealer CRM through 10 companies, first expansion, visible contact and two frames",
        "background": "one local fake IMAP session in IDLE, no messages or push",
        "policy": "No replacements. Keep failures. Stop on fixture, identity or cold-path uncertainty.",
        "host": platform.platform(),
        "os": platform.freedesktop_os_release()["PRETTY_NAME"],
        "cpu": next(
            s.split(":", 1)[1].strip()
            for s in Path("/proc/cpuinfo").read_text().splitlines()
            if s.startswith("model name")
        ),
        "affinity": len(os.sched_getaffinity(0)),
        "cgroup": {
            k: Path("/sys/fs/cgroup", k).read_text().strip()
            for k in ("cpu.max", "memory.max")
        },
        "docker": subprocess.check_output(
            ["docker", "version", "--format", "{{.Server.Version}}"], text=True
        ).strip(),
        "python": platform.python_version(),
        "versions": {
            k: importlib.metadata.version(k) for k in ("playwright", "psutil")
        },
    }


async def run(args):
    packet = args.packet.read_bytes()
    design = capture(args, packet)
    with (args.out / "design.json").open("x") as out:
        print(json.dumps(design, indent=2), file=out)
    with (
        (args.out / "attempts.jsonl").open("x") as log,
        (args.out / "samples.jsonl").open("x") as samples,
    ):
        async with async_playwright() as pw:
            i = 0
            for engine, orders in ORDER.items():
                for pair, order in enumerate(orders, 1):
                    for rc in order:
                        i += 1
                        label = {"index": i, "engine": engine, "pair": pair, "rc": rc}
                        print(
                            json.dumps({**label, "utc": now(), "event": "start"}),
                            file=log,
                            flush=True,
                        )
                        start = monotonic_ns()
                        result = None
                        try:
                            result = await page.one(
                                pw, engine, rc, packet, crm_only=True
                            )
                            assert (
                                result["fixture"] == design["fixture"]
                                and result["version"] == design["engines"][engine]
                            )
                            assert result["health"] == {
                                "status": "ok",
                                "core": False,
                                "version": "6.1.0",
                            }
                            assert result["requests"][0] == {
                                "path": "/crm",
                                "navigation": True,
                                "status": 200,
                            }
                            assert [
                                r["path"] for r in result["requests"] if r["navigation"]
                            ] == ["/crm"]
                            assert sorted(r["path"] for r in result["requests"]) == [
                                "/crm",
                                "/static/styles.css",
                                "/static/workbench.png",
                            ]
                            assert all(r["status"] == 200 for r in result["requests"])
                            assert not result["errors"] and "passive" not in result
                        except BaseException as exc:
                            print(
                                json.dumps(
                                    {
                                        **label,
                                        "utc": now(),
                                        "event": "failed",
                                        "type": type(exc).__name__,
                                        "details": traceback.format_exc(),
                                        "partial": result,
                                    }
                                ),
                                file=log,
                                flush=True,
                            )
                            raise
                        print(
                            json.dumps({**label, **result}, separators=(",", ":")),
                            file=samples,
                            flush=True,
                        )
                        print(
                            json.dumps(
                                {
                                    **label,
                                    "utc": now(),
                                    "event": "finish",
                                    "wall_ms": page.ms(start),
                                    "crm_checked_ms": result["crm_checked_ms"],
                                }
                            ),
                            file=log,
                            flush=True,
                        )
                        print(i, engine, pair, rc, result["crm_checked_ms"], flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    parser.add_argument("out", type=Path)
    asyncio.run(run(parser.parse_args()))
