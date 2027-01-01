"""One instrumented service launch under the contention workload, outside percentiles."""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep

import psutil

from contended import LAUNCH, LOAD, SEED, cpu, get

# No eager imports of any application or framework module. Each marker denotes
# the start of an import, not the exclusive time of the module named there.
PROBE = r"""
import sys, time
selected = {
    "app.server", "uvicorn", "app.config", "desktop", "anyio",
    "starlette.applications", "app.agent_api", "app.features", "app.views",
    "jinja2", "app.main", "app.services.inbox"
}
def mark(name):
    print(name, time.monotonic_ns(), time.process_time_ns(), flush=True)

def record(event, args):
    if event == "import" and args[0] in selected:
        selected.discard(args[0])
        mark(args[0])
    elif event == "socket.bind":
        mark("bind")
sys.addaudithook(record)
mark("script")
"""


def capture(python):
    with TemporaryDirectory() as home, socket.socket() as s:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=home,
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
            WORKBENCH_DATA_DIR=home,
            DRY_RUN_EMAIL="true",
            WORKBENCH_INBOXES=json.dumps(
                {"sample": {"host": "invalid", "username": "fixture"}}
            ),
        )
        subprocess.run([python, "-c", SEED], cwd=home, env=env, check=True)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with subprocess.Popen(
            [sys.executable, "-I", "-c", LOAD], cwd=home, env=env,
            stdout=subprocess.PIPE,
        ) as load:
            try:
                assert load.stdout.readline().strip() == b"ready"
                worker = psutil.Process(load.pid)
                before = cpu(worker)
                start = monotonic_ns()
                with subprocess.Popen(
                    [python, "-c", PROBE + LAUNCH, str(port)], cwd=home, env=env,
                    stdout=subprocess.PIPE,
                ) as proc:
                    try:
                        for _ in range(1000):
                            try:
                                get(port, "/health")
                                break
                            except OSError:
                                if proc.poll() is not None:
                                    raise
                                sleep(0.01)
                        else:
                            raise TimeoutError("health")
                        ready = monotonic_ns()
                        ready_cpu = cpu(psutil.Process(proc.pid))
                        cost, size = get(port, "/inbox")
                        stop = monotonic_ns()
                        used = cpu(worker) - before
                    finally:
                        proc.terminate()
                        log = proc.communicate(timeout=20)[0].decode()
                        assert "blocked connect" not in log
            finally:
                load.terminate()
    marks = []
    for line in log.splitlines():
        name, when, process = line.split()
        if int(when) > stop:
            continue
        assert name != "app.main"
        marks.append(dict(
            stage=name,
            elapsed_ms=round((int(when) - start) / 1e6, 3),
            process_cpu_ms=round(int(process) / 1e6, 3),
        ))
    assert size > 0 and used > 0
    return dict(
        marks=marks,
        ready_ms=round((ready - start) / 1e6, 3),
        ready_cpu_ms=round(ready_cpu * 1000),
        worker_cpu_ms=round(used * 1000),
        inbox_http_ms=cost,
        bytes=size,
    )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", required=True)
    print(json.dumps(capture(parser.parse_args().python), indent=2))
