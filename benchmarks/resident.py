"""Cold native resource payloads on Linux. Only the parent connects, only to loopback."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlencode

import psutil
import measure
import large_inbox
from native_setup import BOOT

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.test_native610 import Payload, request
from scripts.test_setup610 import OUT

ACCOUNT = '{"sample":{"host":"invalid","username":"fixture"}}'
ROUNDS = 20
BUILDS = ("610.5", "610.6")


class Child(Payload):
    def launch(self, *args):
        p = super().launch(*args)
        self.service = psutil.Process(p.pid)
        return p


def fixture(root, python):
    with TemporaryDirectory() as tmp:
        env = dict(PATH=os.environ["PATH"], HOME=tmp, PYTHONPATH=str(root),
                   WORKBENCH_DATA_DIR=tmp, DRY_RUN_EMAIL="true", WORKBENCH_INBOXES=ACCOUNT)
        subprocess.run([python, "-B", "-c", measure.SEED + large_inbox.SEED],
                       cwd=tmp, env=env, check=True)
        path = Path(tmp) / "workbench.db"
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA wal_checkpoint(truncate)").fetchone()[0] == 0
            for table, expected in (("inbox_headers", 10000), ("address_cards", 10000),
                                    ("companies", 1000), ("contacts", 1000), ("email_drafts", 100)):
                assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == expected
        return path.read_bytes()


def ms(start):
    return round(1000 * (monotonic() - start), 3)


def run(payload, home, seed, row):
    blank = row["mode"] == "new"
    if not blank:
        (home / "data").mkdir(parents=True)
        (home / ".native-profile").write_text("Workbench Native 6.1.0\n")
        (home / ".env").write_text("WORKBENCH_INBOXES='" + ACCOUNT + "'\n")
        (home / "data/workbench.db").write_bytes(seed)
    override = ["-c", BOOT, payload.program, payload.resources / "packages", home]
    times, memory, states = {}, {}, {}
    row.update(ms=times, memory=memory, core=states)

    def sample(tag):
        snap = measure.measure(payload.service)
        memory[tag] = [snap[k] for k in ("rss", "pss", "cpu_ms", "threads")]

    def check(tag):
        status, _, data = request(h, "/health", cookie)
        assert status == 200
        states[tag] = json.loads(data)["core"]
        sample(tag)

    def pause(tag):
        # Two fixed pairs only. No requests during the measurement.
        if row["pair"] in (1, 2):
            start = monotonic()
            sleep(3)
            times[tag] = ms(start)
            sample(tag)

    start = monotonic()
    with payload.session(home, override) as h:
        times["ready"] = ms(start)
        sample("ready")
        assert h["welcome"] is blank
        start = monotonic()
        code, headers, page = request(h, "/welcome" if blank else "/inbox", {"X-Workbench-Launch": h["grant"]})
        times["first"] = ms(start)
        assert code == 200 and (blank or b"Synthetic mail 10000" in page)
        cookie = {"Cookie": headers["set-cookie"].split(";")[0]}
        check("first")

        def call(tag, path, form=None):
            hdr = dict(cookie)
            if form:
                hdr.update({"Origin": "http://127.0.0.1:" + str(h["port"]),
                            "Content-Type": "application/x-www-form-urlencoded"})
            body = urlencode(form, doseq=True) if form else None
            t = monotonic()
            status, _, data = request(h, path, hdr, body=body)
            times[tag] = ms(t)
            assert status == (303 if form else 200), (path, status)
            return data

        if not blank:
            call("crm", "/crm")
        call("templates", "/templates")
        if not blank:
            call("records", "/send-records")
        call("dashboard", "/")
        check("before_queue")
        for name in ("queue", "queue_repeat"):
            assert json.loads(call(name, "/queue/handoff/status"))["status"] == "idle"
            if name == "queue":
                sample(name)
        call("senders", "/senders")
        if not blank:
            assert call("draft", "/drafts/1/preview") == b"x" * 8192
        call("inbox", "/inbox")
        check("browse")
        times["browse_sum"] = round(sum(v for k, v in times.items() if k != "ready"), 3)
        pause("browse_idle")
        if blank:
            call("setup", "/welcome", OUT)
            assert b"reader@example.test" in call("saved", "/senders")
            check("saved")
        call("rules", "/rules")
        check("after_rules")
        if not states["after_rules"]:
            call("sync_status", "/api/sync/bd-database/status")
        check("activated")
        assert states["activated"]
        call("rules_repeat", "/rules")
        call("queue_hot", "/queue/handoff/status")
        call("back", "/inbox")
        check("back")
        times["all_sum"] = round(sum(v for k, v in times.items() if k not in
            ("ready", "browse_sum", "browse_idle")), 3)
        pause("full_idle")
        start = monotonic()
    times["exit"] = ms(start)
    assert not payload.service.is_running() and not (home / "agent.sock").exists()
    with closing(sqlite3.connect(home / "data/workbench.db")) as db:
        assert db.execute("SELECT count(*) FROM activity_records").fetchone()[0] == 0
    row["exit"] = 0


def schedule():
    for r in range(ROUNDS):
        for mode in (("loaded", "new") if r % 2 == 0 else ("new", "loaded")):
            for build in (BUILDS if r % 2 == 0 else BUILDS[::-1]):
                yield r + 1, mode, build


def stats(path):
    meta, *rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["pair"], r["mode"], r["build"]) for r in rows] == list(schedule())
    assert all(r["exit"] == 0 for r in rows)

    def pair(values):
        v = sorted(values)
        return [round(v[ceil(len(v) * p) - 1], 3) for p in (.5, .95)]

    for mode in ("loaded", "new"):
        for version in BUILDS:
            group = [r for r in rows if (r["mode"], r["build"]) == (mode, version)]
            print(mode, version, "n", len(group), "P50 P95")
            for key in group[0]["ms"]:
                if "idle" not in key:
                    print(key, *pair(g["ms"][key] for g in group))
            for key in group[0]["memory"]:
                if "idle" not in key:
                    values = [g["memory"][key] for g in group]
                    print(key, "RSS MiB", *pair(x[0]/2**20 for x in values),
                          "PSS MiB", *pair(x[1]/2**20 for x in values),
                          "CPU ms", *pair(x[2] for x in values), "threads", sorted(set(x[3] for x in values)))
            for key in group[0]["core"]:
                print("core", key, sum(g["core"][key] for g in group))
            for key, before in (("browse_idle", "browse"), ("full_idle", "back")):
                print(key, "CPU ms", [g["memory"][key][2] - g["memory"][before][2]
                                      for g in group if key in g["memory"]])


if __name__ == "__main__":
    if not __debug__ or not sys.platform.startswith("linux"):
        raise SystemExit("Requires Linux and assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path, nargs="?")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.report:
        stats(args.report)
        raise SystemExit()
    lab = args.lab.resolve()
    payloads = {key: Child(lab / folder) for key, folder in zip(BUILDS, ("n2", "n3"))}
    assert all(p.info["CFBundleVersion"] == key for key, p in payloads.items())
    assert len({p.python for p in payloads.values()}) == 1
    seed = fixture(lab / "base", os.environ["WB_FIXTURE_PYTHON"])
    print(json.dumps(dict(system=platform.platform(), python=platform.python_version(),
                          seed_bytes=len(seed), sha256=sha256(seed).hexdigest(), pairs=ROUNDS,
                          memory_fields=["rss_bytes", "pss_bytes", "cpu_ms", "threads"],
                          mode="host-python, audit blocks outbound, SMTP dry, IDLE off")), flush=True)
    for number, mode, version in schedule():
        record = dict(pair=number, mode=mode, build=version)
        try:
            with TemporaryDirectory(dir="/tmp") as tmp:
                run(payloads[version], Path(tmp) / "private", seed, record)
        finally:
            print(json.dumps(record, separators=(",", ":")), flush=True)
