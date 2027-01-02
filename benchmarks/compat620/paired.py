"""Service-only paired test. Run with python -B paired.py /path/to/runtime/python."""

import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "benchmarks"))
from measure import LAUNCH, SEED, diff, get, measure, psutil

A = "7ee8335d441471082b84f20d5f0012a0086e53cf"
B = "f35d467ad0c6b1c1d51c58be04eb5e39018b2d90"
order = "ABBA" + "BAAB"
runtime = os.path.abspath(sys.argv[1])
pages = [
    "/",
    "/crm?library=dealer",
    "/send-records",
    "/templates",
    "/settings",
    "/planner",
    "/rules",
]
guard = """
import sys
def block(ev,args):
    if ev in ('smtplib.connect','smtplib.send','socket.connect','socket.getaddrinfo','socket.sendto','os.system','subprocess.Popen'):
        print('blocked attempt',ev,flush=True)
        raise PermissionError(ev)
sys.addaudithook(block)
"""


def trial(src):
    with tempfile.TemporaryDirectory() as home:
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": home,
            "WORKBENCH_DATA_DIR": home,
            "PYTHONPATH": str(src),
            "PYTHONNOUSERSITE": "1",
            "DRY_RUN_EMAIL": "true",
            "BOUNCE_SCAN_ENABLED": "false",
        }
        assert b"blocked attempt" not in subprocess.check_output(
            [runtime, "-c", guard + SEED], cwd=home, env=env
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        start = time.monotonic()
        child = subprocess.Popen(
            [runtime, "-c", guard + LAUNCH, str(port)],
            cwd=home,
            env=env,
            stdout=subprocess.PIPE,
        )
        try:
            while True:
                try:
                    get(port, "/health")
                    break
                except OSError:
                    if child.poll() is not None or time.monotonic() - start > 20:
                        raise
                    time.sleep(0.005)
            row = {"ready_ms": round((time.monotonic() - start) * 1000, 3)}
            proc = psutil.Process(child.pid)
            time.sleep(1.3)
            before = measure(proc)
            time.sleep(5)
            row["idle"] = measure(proc)
            row["delta"] = diff(before, row["idle"])
            row["pages"] = {}
            for path in pages:
                vals = [get(port, path) for _ in range(6)]
                row["pages"][path] = {
                    "ms": [v[0] for v in vals],
                    "bytes": vals[0][1],
                    "after": measure(proc),
                }
            return row
        finally:
            child.terminate()
            output = child.communicate(timeout=20)[0]
            assert b"blocked attempt" not in output and b"blocked connect" not in output


os.umask(0o077)
print(
    json.dumps(
        {
            "platform": platform.platform(),
            "order": order,
            "commits": {"A": A, "B": B},
            "pages": pages,
            "python": subprocess.check_output([runtime, "-V"], text=True).strip(),
            "cpu": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
            "memory": Path("/sys/fs/cgroup/memory.max").read_text().strip(),
        }
    ),
    flush=True,
)
with tempfile.TemporaryDirectory() as root:
    for label, ref in [("A", A), ("B", B)]:
        src = Path(root) / label
        src.mkdir()
        subprocess.run(
            ["tar", "-xf", "-", "-C", src],
            input=subprocess.check_output(
                ["git", "archive", ref, "app", "desktop.py", "VERSION", "templates"]
            ),
            check=True,
        )
    for label in order:
        print(json.dumps(dict(label=label, **trial(Path(root) / label))), flush=True)
