"""Six balanced orders. One generated SQLite snapshot, new process/profile per trial."""

import argparse
import base64
from contextlib import ExitStack, closing
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlencode
import zlib

PAGES = [
    "/",
    "/inbox",
    "/address-book",
    "/crm?library=dealer",
    "/send-records",
    "/templates",
    "/settings",
    "/planner",
]
ORDERS = ("123", "321", "231", "132", "312", "213")


def trial(home, root, python, mode, idle, dispatch):
    import psutil
    from measure import LAUNCH, measure, diff, get

    env = dict(
        PATH=os.environ["PATH"],
        HOME=home,
        PYTHONPATH=root,
        WORKBENCH_DATA_DIR=home,
        DRY_RUN_EMAIL="true",
        BOUNCE_SCAN_ENABLED="false",
        PYTHONNOUSERSITE="1",
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    def request(path, fields=None):
        start = monotonic()
        with closing(HTTPConnection("127.0.0.1", port, timeout=30)) as client:
            if fields:
                client.request(
                    "POST",
                    path,
                    urlencode(fields),
                    {"Content-Type": "application/x-www-form-urlencoded"},
                )
            else:
                client.request("GET", path)
            response = client.getresponse()
            body = response.read()
            cost = round(1000 * (monotonic() - start), 3)
            if fields and path == "/templates":
                assert response.status == 303 and "immutable" in response.getheader(
                    "location"
                )
                return cost, None
            assert response.status == 200, (path, response.status)
            return cost, json.loads(body)

    def sample():
        result = measure(service)
        return {k: result[k] for k in ("rss", "pss", "peak_rss", "threads", "cpu_ms")}

    def quiet():
        a = measure(service)
        start = monotonic()
        sleep(12)
        elapsed = monotonic() - start
        return dict(seconds=round(elapsed, 3), delta=diff(a, measure(service)))

    start = monotonic()
    proc = subprocess.Popen(
        [python, "-c", LAUNCH, str(port)], env=env, cwd=home, stdout=subprocess.PIPE
    )
    try:
        for _ in range(1500):
            try:
                if request("/health")[1]["status"] == "ok":
                    break
            except OSError:
                if proc.poll() is not None:
                    raise
                sleep(0.005)
        else:
            raise TimeoutError("health")
        ready = round(1000 * (monotonic() - start), 3)
        service = psutil.Process(proc.pid)
        out = dict(ready_ms=ready, ready=sample(), pages={})
        if idle and not dispatch:
            out["idle_ready"] = quiet()
        pages = PAGES.copy()
        if mode == "direct":
            pages.remove("/templates")
            pages.insert(0, "/templates")
        for path in pages:
            t, n = get(port, path)
            out["pages"][path] = dict(ms=t, bytes=n, **sample())
        out["views"] = sample()
        out["core_views"] = request("/health")[1]["core"]
        if idle and not dispatch:
            out["idle_views"] = quiet()
        out["warm_ms"] = {
            path: [get(port, path)[0] for _ in range(3)] for path in pages
        }
        if mode == "direct":
            out["save_ms"], _ = request(
                "/templates",
                dict(
                    name="Local sample",
                    subject="Hi {{ company }}",
                    body_html="<p>Hello {{ first_name }}</p>",
                    template_type="first_touch",
                ),
            )
            out["editor"] = sample()
            out["core_editor"] = request("/health")[1]["core"]
            out["back_to_list_ms"] = get(port, "/templates")[0]
        out["plan_ms"], plan = request(
            "/api/planner/run", dict(customer_library="dealer", limit=50)
        )
        assert plan["ok"] and plan["read_only"]
        out["summary"] = plan["summary"]
        if dispatch:
            out["core_plan"] = request("/health")[1]["core"]
            out["planned"] = sample()
            out["force_ms"], handoff = request("/queue/handoff/status")
            assert handoff["status"] == "idle" and handoff["queued"] == 0
        assert request("/health")[1]["core"]
        out["full"] = sample()
        if idle:
            out["idle_full"] = quiet()
        out["plan_warm_ms"] = request(
            "/api/planner/run", dict(customer_library="dealer", limit=50)
        )[0]
        with closing(
            sqlite3.connect(Path(home, "workbench.db").as_uri() + "?mode=ro", uri=True)
        ) as db:
            assert db.execute("SELECT count(*) FROM email_drafts").fetchone()[0] == 100
            assert (
                db.execute("SELECT count(*) FROM activity_records").fetchone()[0] == 0
            )
            assert db.execute("SELECT count(*) FROM email_templates").fetchone()[
                0
            ] == 2 + (mode == "direct")
        return out
    finally:
        proc.terminate()
        assert b"blocked connect" not in proc.communicate(timeout=30)[0]


def worker():
    root, python, meter = sys.argv[2:]
    sys.path.insert(0, meter)
    seed = zlib.decompress(base64.b64decode(sys.stdin.readline()))
    print(hashlib.sha256(seed).hexdigest(), sys.version.split()[0], flush=True)
    for line in sys.stdin:
        mode, idle, dispatch = json.loads(line)
        with TemporaryDirectory() as home:
            Path(home, "workbench.db").write_bytes(seed)
            print(json.dumps(trial(home, root, python, mode, idle, dispatch)), flush=True)


def compare(args):
    from measure import SEED

    root = Path(args.source).resolve()
    with TemporaryDirectory() as work:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=work,
            PYTHONPATH=str(root),
            WORKBENCH_DATA_DIR=work,
            DRY_RUN_EMAIL="true",
        )
        subprocess.run([args.python, "-c", SEED], env=env, cwd=work, check=True)
        with closing(sqlite3.connect(Path(work, "workbench.db"))) as db:
            assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        seed = Path(work, "workbench.db").read_bytes()
    digest = hashlib.sha256(seed).hexdigest()
    packet = base64.b64encode(zlib.compress(seed)).decode() + "\n"
    source = Path(__file__).read_text()
    with ExitStack() as stack:

        def boot(target, docker):
            if docker:
                image = subprocess.check_output(
                    ["docker", "image", "inspect", target, "--format", "{{.Id}}"],
                    text=True,
                ).strip()
                cmd = [
                    "docker",
                    "run",
                    "--pull=never",
                    "--rm",
                    "-i",
                    "--network",
                    "none",
                    "--read-only",
                    "--tmpfs",
                    "/tmp:mode=1777,size=128m",
                    "--tmpfs",
                    "/profile:uid=10001,gid=10001,mode=0700",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--pids-limit",
                    "64",
                    "-v",
                    str(Path(args.driver).resolve()) + ":/driver:ro",
                    image,
                    "python",
                    "-c",
                    source,
                    "worker",
                    "/opt/workbench",
                    "python",
                    "/driver",
                ]
            else:
                cmd = [
                    sys.executable,
                    "-c",
                    source,
                    "worker",
                    str(Path(target).resolve()),
                    args.python,
                    str(Path(__file__).parent.resolve()),
                ]
            c = subprocess.Popen(
                cmd, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
            stack.callback(c.wait, 45)
            stack.callback(c.stdin.close)
            c.stdin.write(packet)
            c.stdin.flush()
            check, version = c.stdout.readline().split()
            assert check == digest
            return c, dict(
                python=version,
                id=image
                if docker
                else subprocess.check_output(
                    ["git", "-C", str(target), "rev-parse", "HEAD"], text=True
                ).strip(),
            )

        for label, targets in [("linux", args.roots), ("docker", args.images)]:
            procs = {
                k: boot(t, label == "docker")
                for k, t in zip("123", targets, strict=True)
            }
            print(
                json.dumps(
                    dict(
                        platform=label,
                        fixture=digest,
                        versions={k: d for k, (_, d) in procs.items()},
                    )
                ),
                flush=True,
            )
            for mode in ("sequence", "direct"):
                for index, order in enumerate(ORDERS):
                    for k in order:
                        proc = procs[k][0]
                        proc.stdin.write(
                            json.dumps([mode, mode == "sequence" and index == 0, args.dispatch]) + "\n"
                        )
                        proc.stdin.flush()
                        row = json.loads(proc.stdout.readline())
                        print(
                            json.dumps(
                                dict(
                                    platform=label, mode=mode, trial=index, rc=k, **row
                                ),
                                separators=(",", ":"),
                            ),
                            flush=True,
                        )
                        print(
                            label,
                            mode,
                            index,
                            k,
                            row["pages"]["/templates"]["ms"],
                            row["plan_ms"],
                            flush=True,
                            file=sys.stderr,
                        )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions")
    if sys.argv[1:2] == ["worker"]:
        worker()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--dispatch", action="store_true")
        parser.add_argument("--roots", nargs=3, required=True)
        parser.add_argument("--images", nargs=3, required=True)
        parser.add_argument("--driver", required=True)
        parser.add_argument("--source", required=True)
        parser.add_argument("--python", required=True)
        compare(parser.parse_args())
