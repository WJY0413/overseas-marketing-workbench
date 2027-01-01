"""External differential check using released HTTP behavior and SQLite, no internal APIs.
Only creates and inspects temporary synthetic databases. Both profiles start from the
same blank mail/CRM installation. No pre-existing user data paths are accepted.
"""

import argparse
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import urlencode


@contextmanager
def server(python, program, home):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "WORKBENCH_DATA_DIR": str(home),
        "PYTHONPATH": str(program),
        "PYTHONNOUSERSITE": "1",
        "WORKBENCH_PORT": str(port),
        "DRY_RUN_EMAIL": "true",
        "WORKBENCH_AGENT_WRITE": "false",
    }
    code = """
import sys,runpy
def offline(event,args):
    if event=='socket.connect':
        print('connect attempt',flush=True)
        raise PermissionError
sys.addaudithook(offline)
runpy.run_module("app.server",run_name="__main__")
"""
    proc = subprocess.Popen(
        [python, "-B", "-P", "-c", code], env=env, cwd=home, stdout=subprocess.PIPE
    )

    def http(path, data=None, origin=None):
        with closing(HTTPConnection("127.0.0.1", port, timeout=15)) as client:
            headers = {"Origin": origin} if origin else {}
            if data is None:
                client.request("GET", path, headers=headers)
            else:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                client.request("POST", path, body=urlencode(data), headers=headers)
            r = client.getresponse()
            return r.status, r.getheader("location"), r.read()

    try:
        for _ in range(600):
            if proc.poll() is not None:
                raise RuntimeError("service exited")
            try:
                if http("/health")[0] == 200:
                    break
            except OSError:
                sleep(0.02)
        else:
            raise TimeoutError("not ready")
        yield http
    finally:
        proc.terminate()
        assert b"connect attempt" not in proc.communicate(timeout=15)[0]


def run(opts):
    old = Path(opts.before).resolve()
    new = Path(opts.after).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        seed = root / "synthetic"
        seed.mkdir()
        with server(opts.python, old, seed) as http:
            for i in range(12):
                assert (
                    http(
                        "/crm/companies",
                        {"company": f"Fixture {i:02}", "library": "dealer"},
                    )[0]
                    == 303
                )
        with closing(sqlite3.connect(seed / "workbench.db")) as db, db:
            db.execute(
                "UPDATE companies SET status=? WHERE standard_company_name='Fixture 00'",
                ("\tNO_GO\r",),
            )
        observed = []
        states = []
        for key, program in [("before", old), ("after", new)]:
            home = root / key
            home.mkdir()
            with (
                closing(sqlite3.connect(seed / "workbench.db")) as src,
                closing(sqlite3.connect(home / "workbench.db")) as dst,
            ):
                src.backup(dst)
            pages = []

            def compare(path, status=200, data=None, origin=None):
                result = http(path, data, origin)
                assert result[0] == status, (key, path, result[0])
                pages.append(result)
                return result[2].decode("utf8")

            with server(opts.python, program, home) as http:
                assert not json.loads(http("/health")[2])["core"]
                a = compare("/crm?library=dealer")
                b = compare("/crm?library=dealer&page=2")
                assert (
                    a.count('class="crm-company"') == 10
                    and b.count('class="crm-company"') == 1
                )
                assert "Fixture 00" not in a + b
                assert "Fixture 00" in compare("/crm?no_go_query=Fixture")
                payload = {
                    "company": " R&D <Local> ",
                    "country": " US ",
                    "priority": "A",
                    "library": "terminal",
                    "notes": "review / α + &",
                    "region": " West ",
                }
                compare("/crm/companies", 403, payload, "https://external.invalid")
                for form in (
                    payload,
                    payload,
                    {"company": "Fixture 00", "library": "terminal"},
                ):
                    compare("/crm/companies", 303, form)
                assert "R&amp;D &lt;Local&gt;" in compare("/crm")
                compare("/send-records")
                states.append(json.loads(http("/health")[2])["core"])
            # Persisted data must also survive a restart under the original RC.
            with server(opts.python, old, home) as http:
                assert "R&amp;D &lt;Local&gt;" in compare("/crm")
            with closing(sqlite3.connect(home / "workbench.db")) as db:
                db.row_factory = sqlite3.Row
                assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert db.execute("SELECT count(*) FROM companies").fetchone()[0] == 13
                assert (
                    db.execute(
                        "SELECT status FROM companies WHERE standard_company_name='Fixture 00'"
                    ).fetchone()[0]
                    == "\tNO_GO\r"
                )
                for table in [
                    "contacts",
                    "email_drafts",
                    "email_events",
                    "activity_records",
                ]:
                    assert (
                        db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
                    )
                row = dict(
                    db.execute(
                        "SELECT * FROM companies WHERE standard_company_name='R&D <Local>'"
                    ).fetchone()
                )
                for k in ["company_id", "domain", "created_at", "updated_at"]:
                    assert row.pop(k)
                observed.append((pages, row))
        assert observed[0] == observed[1]
        assert states == [True, False]
        return {
            "equal_http_responses": len(pages),
            "equal_stable_company_columns": len(row),
            "core_loaded": states,
            "legacy_reopen": True,
            "integrity": "ok",
            "no_go_preserved": True,
            "contacts_drafts_events_activity": [0, 0, 0, 0],
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--python", required=True)
    if not __debug__:
        raise SystemExit("Do not use python -O")
    print(json.dumps(run(parser.parse_args()), indent=2))
