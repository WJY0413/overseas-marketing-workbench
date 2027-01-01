"""Capture actual import boundaries without wrapping timed requests or reading a profile."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from large_inbox import SEED as MAIL
from measure import SEED


TRACE = """
import json,sys,threading
def offline(event, args):
    if event == 'socket.connect':
        raise AssertionError('offline')
sys.addaudithook(offline)
from starlette.testclient import TestClient
from app.entry import app
result={}
def snapshot(stage):
    tracked=("fastapi","sqlalchemy","sqlmodel","pydantic","smtplib","imapclient")
    result[stage]=dict(core=client.get("/health").json()["core"],
        app=sorted(k for k in sys.modules if k.startswith("app.")),
        libraries=[k for k in tracked if k in sys.modules],
        threads=len(threading.enumerate()))
with TestClient(app) as client:
    snapshot("ready")
    for path in ("/inbox","/templates","/settings","/planner"):
        response=client.get(path)
        assert response.status_code==200
        if path=="/inbox":assert "Synthetic mail 10000" in response.text
        snapshot(path)
    response=client.post("/templates",data=dict(name="Local sample",subject="Hi {{ company }}",
                  body_html="<p>Hello {{ first_name }}</p>"),follow_redirects=False)
    assert response.status_code==303 and "immutable" in response.headers["location"]
    snapshot("save")
    response=client.post("/api/planner/run",data=dict(customer_library="dealer",limit=50))
    assert response.status_code==200 and response.json()["read_only"]
    snapshot("run")
    assert client.get("/queue/handoff/status").status_code==200
    snapshot("dispatch")
print(json.dumps(result))
"""


def capture(args):
    result = {}
    for version, root in zip(("rc1", "rc2", "rc3"), args.roots, strict=True):
        with TemporaryDirectory() as home:
            env = dict(
                PATH=os.environ["PATH"],
                HOME=home,
                PYTHONPATH=str(Path(root).resolve()),
                WORKBENCH_DATA_DIR=home,
                WORKBENCH_INBOXES=json.dumps(
                    {"sample": {"host": "invalid", "username": "fixture"}}
                ),
                DRY_RUN_EMAIL="true",
            )
            subprocess.run(
                [args.python, "-c", SEED + MAIL], cwd=home, env=env, check=True
            )
            raw = subprocess.check_output([args.python, "-c", TRACE], cwd=home, env=env)
            result[version] = json.loads(raw)
    assert result["rc2"]["/inbox"]["app"] == result["rc3"]["/inbox"]["app"]
    assert result["rc2"]["/templates"]["core"]
    assert not result["rc3"]["/planner"]["core"]
    assert "app.scheduler" not in result["rc3"]["save"]["app"]
    assert all(data["dispatch"]["core"] for data in result.values())
    assert result["rc1"]["run"]["core"] and result["rc2"]["run"]["core"]
    assert result["rc3"]["run"]["core"] != args.deferred_plan
    if args.deferred_plan:
        assert not set(result["rc3"]["run"]["app"]) & {
            "app.main", "app.scheduler", "app.services.queue",
            "app.services.importer", "app.services.mailer",
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deferred-plan", action="store_true")
    parser.add_argument("--python", required=True)
    parser.add_argument("--roots", required=True, nargs=3)
    capture(parser.parse_args())
