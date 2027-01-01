"""Contemporaneous process footprints, no inference about absolute mathematical minima."""

import sys
import tempfile
import os
import subprocess
import json
from measure import measure
import psutil

result = {}
with tempfile.TemporaryDirectory() as home:
    for name, stmt in (
        ("base", "pass"),
        (
            "sqlite",
            "import sqlite3; c=sqlite3.connect(':memory:'); c.execute('SELECT 1')",
        ),
        ("async", "import asyncio,sqlite3,uvicorn"),
        (
            "shell",
            "import asyncio,sqlite3,uvicorn,starlette.applications,starlette.templating",
        ),
    ):
        p = subprocess.Popen(
            [sys.argv[1], "-I", "-c", stmt + "; print('ready',flush=True); input()"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=home,
            env=dict(PATH=os.environ["PATH"], HOME=home),
        )
        assert p.stdout.readline() == b"ready\n"
        result[name] = measure(psutil.Process(p.pid))
        p.communicate(b"\n")
print(json.dumps(result, indent=2))
