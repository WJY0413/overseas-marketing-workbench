"""Container-only comparison: Mutt reading a local Maildir through a PTY, no accounts."""

import json
import os
import pty
import select
import subprocess
import tempfile
import time
from pathlib import Path


def sample(pid):
    values = {}
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if line.startswith(("Pss:", "Rss:")):
            key, value, _ = line.split()
            values[key.rstrip(":")] = int(value) * 1024
    stat = Path(f"/proc/{pid}/stat").read_text().split()
    values["cpu_ms"] = (int(stat[13]) + int(stat[14])) * 1000 / os.sysconf("SC_CLK_TCK")
    return values


with tempfile.TemporaryDirectory() as folder:
    path = Path(folder)
    (path / "Mail").mkdir()
    for sub in ("cur", "tmp", "new"):
        (path / sub).mkdir()
    for number in range(1000):
        (path / f"new/{number}").write_text(
            f"From: Sender <demo@example.test>\nTo: reader@example.test\nSubject: Header {number}\nDate: Fri, 1 Jan 2027 00:00:00 +0000\nMessage-ID: <{number}@example.test>\n\nBody\n"
        )
    master, slave = pty.openpty()
    start = time.monotonic()
    process = subprocess.Popen(
        ["mutt", "-n", "-F", "/dev/null", "-R", "-f", folder],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env={"HOME": folder, "PATH": os.environ["PATH"], "TERM": "xterm", "LANG": "C"},
    )
    try:
        screen = b""
        while b"Header " not in screen and time.monotonic() - start < 8:
            if select.select([master], [], [], 0.2)[0]:
                screen += os.read(master, 65536)
        assert b"Header " in screen, screen[-400:]
        shown = (time.monotonic() - start) * 1000
        while select.select([master], [], [], 0.3)[0]:
            os.read(master, 65536)
        first = sample(process.pid)
        time.sleep(12)
        last = sample(process.pid)
        print(
            json.dumps(
                {
                    "version": subprocess.check_output(["mutt", "-v"], text=True).splitlines()[0],
                    "maildir": 1000,
                    "first_header_ms": shown,
                    "idle_s": 12,
                    "before": first,
                    "after": last,
                },
                indent=2,
            )
        )
    finally:
        process.terminate()
        process.wait(timeout=5)
        os.close(slave)
        os.close(master)
