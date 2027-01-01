"""One two-way PLAN run. Journal outside the original contended.trial timer."""

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import contended

HERE = Path(__file__).resolve().parent
DATA = HERE / "results"
NAMES = ("before", "after")
ORDER = [NAMES, NAMES[::-1]] * 10
REVISIONS = (
    "35eefd4921588d851afee4e2290b3b48622b203c",
    "7000a15e161f81d97206bcac4ead3bba32348328",
)
FIXTURE = {
    "contended.py": "9d617e81540d14691f33cb17b482ba6f13f41e77a579098f0fea8b86b9b5329d",
    "large_inbox.py": "c675a96b148a83f4a452fb039c4295ed2d12c572b863cfb5cc55309cd54701f5",
    "measure.py": "fc9ac8e47bdc5dabb25e46076e974f021e642f1610576967365c5f7c908307e2",
    "results/plan/contention.json": "e872440edaaafa1b6b9923fa3d25461b6089b388adbaf427eeb27837c05aea89",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def program(root, folder, rev):
    ref = json.loads((DATA / folder / "identity.json").read_text())
    files = [
        p.relative_to(root).as_posix()
        for p in (root / "app").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]
    files.extend(
        ["VERSION", "desktop.py", "workbench_mcp.py", "requirements-py312.lock"]
    )
    listing = "".join(f"{digest(root / name)}  {name}\n" for name in sorted(files))
    key = hashlib.sha256(listing.encode()).hexdigest()
    assert key == ref["program_manifest_sha256"] and rev == ref["application"]
    assert (root / "VERSION").read_text().strip() == "6.1.0"
    return {
        "path": str(root),
        "application": rev,
        "program_files": len(files),
        "sha256": key,
        "views": len(list((root / "app/__pycache__/views").glob("*.cache"))),
    }


def snapshot(env):
    path = Path(env["HOME"]) / "workbench.db"
    assert path.parent == Path(env["WORKBENCH_DATA_DIR"]) and path.is_file()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        inbox = db.execute(
            "SELECT count(*), min(uid), max(uid), sum(unread) FROM inbox_headers"
        ).fetchone()
        cards = db.execute("SELECT count(*) FROM address_cards").fetchone()[0]
    assert inbox == (10000, 1, 10000, 10000) and cards == 10000
    return {
        "db_sha256": digest(path),
        "headers": inbox[0],
        "unread": inbox[3],
        "cards": cards,
    }


def run(args):
    for name, sha in FIXTURE.items():
        assert digest(HERE / name) == sha
    roots = [Path(x).resolve() for x in (args.before, args.after)]
    plan = {
        "version": "6.1.0",
        "evidence_parent": "7ed6344c98beff1db7258fe38a5c67aff2565857",
        "started_utc": datetime.now(UTC).isoformat(),
        "command": sys.argv,
        "programs": {
            name: program(root, folder, rev)
            for name, root, folder, rev in zip(
                NAMES, roots, ("plan", "live"), REVISIONS, strict=True
            )
        },
        "pairs": args.pairs,
        "order": ORDER,
        "limit_ms": 1500,
        "rank": [10, 19],
        "load": "one continuous zlib.compress(bytes(range(256))*4096, 1) worker",
        "load_timeout_s": 480,
        "inputs": FIXTURE,
        "machine": platform.platform(),
        "os": platform.freedesktop_os_release()["PRETTY_NAME"],
        "cpu": next(
            s.split(":", 1)[1].strip()
            for s in Path("/proc/cpuinfo").read_text().splitlines()
            if s.startswith("model name")
        ),
        "affinity": len(os.sched_getaffinity(0)),
        "cgroup": {
            f: Path("/sys/fs/cgroup", f).read_text().strip()
            for f in ("cpu.max", "memory.max")
        },
        "python": platform.python_version(),
        "runtime": subprocess.check_output([args.python, "-V"], text=True).strip(),
        "runtime_sha256": digest(Path(args.python)),
        "browser": args.browser,
        "versions": {
            k: importlib.metadata.version(k) for k in ("playwright", "psutil")
        },
    }
    with (args.output / "design.json").open("x") as out:
        print(json.dumps(plan, indent=2), file=out)
    trial = contended.trial
    schedule = [k for pair in ORDER for k in pair]
    start = monotonic()
    with (args.output / "journal.jsonl").open("x") as log:

        def write(**entry):
            print(
                json.dumps({"since_start_s": round(monotonic() - start, 3), **entry}),
                file=log,
                flush=True,
            )

        def observe(app, env, browser, worker):
            i = len(schedule) - len(pending)
            name = pending.pop(0)
            assert Path(env["PYTHONPATH"]) == roots[NAMES.index(name)]
            if i == 0:
                write(event="seed", chromium=browser.version, **snapshot(env))
            write(event="start", index=i + 1, version=name)
            try:
                record = trial(app, env, browser, worker)
            except BaseException as error:
                write(
                    event="failed",
                    index=i + 1,
                    version=name,
                    error=type(error).__name__,
                )
                raise
            write(event="finish", index=i + 1, version=name, record=record)
            if not pending:
                write(event="final", **snapshot(env))
            return record

        pending = schedule.copy()
        contended.trial = observe
        try:
            contended.compare(args)
            assert not pending
        finally:
            contended.trial = trial


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--python", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.set_defaults(browser="/usr/bin/chromium", third=None, pairs=20)
    run(parser.parse_args())
