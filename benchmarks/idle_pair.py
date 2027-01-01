"""Same folder, one account, 50 initial headers. On-demand vs opted-in IDLE."""

import json
import os
import socket
import socketserver
import subprocess
import sys
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import psutil
from mail_flow import APP, ROOT, FakeServer
from measure import diff, measure, get


def run(enabled):
    FakeServer.total = 50
    FakeServer.sessions = 0
    FakeServer.push.clear()
    FakeServer.listening.clear()
    with (
        TemporaryDirectory() as work,
        socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeServer) as server,
    ):
        Thread(target=server.serve_forever, daemon=True).start()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        token = "fixture-" * 5

        def api(name):
            conn = HTTPConnection("127.0.0.1", port, timeout=8)
            try:
                conn.request(
                    "POST",
                    "/api/agent",
                    json.dumps(
                        dict(name="workbench_" + name, arguments={"account": "sample"})
                    ),
                    {
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                )
                res = conn.getresponse()
                assert res.status == 200, res.read()
                return json.loads(res.read())
            finally:
                conn.close()

        env = dict(
            PATH=os.environ["PATH"],
            HOME=work,
            PYTHONPATH=str(ROOT),
            WORKBENCH_DATA_DIR=work,
            WORKBENCH_AGENT_WRITE="true",
            WORKBENCH_AGENT_TOKEN=token,
            DRY_RUN_EMAIL="true",
            WORKBENCH_IDLE_ACCOUNT="sample" if enabled else "",
            WORKBENCH_INBOXES=json.dumps(
                {"sample": {"host": "fixture.invalid", "username": "fixture"}}
            ),
        )
        start = monotonic()
        proc = subprocess.Popen(
            [sys.argv[1], "-c", APP, str(port), str(server.server_address[1])],
            env=env,
            cwd=work,
        )
        try:
            process = psutil.Process(proc.pid)
            for _ in range(500):
                try:
                    get(port, "/health")
                    break
                except OSError:
                    sleep(0.02)
            if enabled:
                assert FakeServer.listening.wait(10)
            else:
                api("sync")
            assert api("search")[0]["uid"] == 50
            row = dict(
                startup_to_50_ms=(monotonic() - start) * 1000,
                connections=FakeServer.sessions,
            )
            sleep(1.5)
            row["before"] = measure(process)
            sleep(12)
            row["idle_12s_delta"] = diff(row["before"], measure(process))
            assert row["connections"] == FakeServer.sessions
            FakeServer.total = 51
            start = monotonic()
            if enabled:
                FakeServer.push.set()
            else:
                api("sync")
            for _ in range(150):
                if api("search")[0]["uid"] == 51:
                    break
                sleep(0.02)
            else:
                raise AssertionError("Missing delivery")
            row["arrival_to_visible_ms"] = (monotonic() - start) * 1000
            row["after_push_delta"] = diff(row["before"], measure(process))
            row["connections_final"] = FakeServer.sessions
            if enabled:
                assert FakeServer.sessions == 1
            return row
        finally:
            proc.terminate()
            proc.wait(timeout=20)
            server.shutdown()


if __name__ == "__main__":
    print(json.dumps({"manual": run(False), "idle": run(True)}, indent=2))
