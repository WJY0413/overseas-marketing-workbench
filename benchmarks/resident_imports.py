"""One offline diagnostic on the staged Python child. No live traffic, UI or accounts."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.test_native610 import Payload

# Run serially with no users or connections. Never reset a running app's pool.
PROBE = """
import gc, json, os, sys, time
from pathlib import Path
sys.path[:0] = [os.path.abspath("program"), os.path.abspath("packages")]
os.chdir(sys.argv[1])
os.environ.clear()
os.environ.update(HOME=os.getcwd(), WORKBENCH_DATA_DIR=os.getcwd(), DRY_RUN_EMAIL="true")
def audit(event, args):
    if event in ("socket.connect", "socket.getaddrinfo"):
        raise PermissionError("offline")
sys.addaudithook(audit)
def mark(name):
    global prev
    now = time.perf_counter()
    memory = {line.split(':')[0]:int(line.split()[1]) for line in
              Path('/proc/self/smaps_rollup').read_text().splitlines()
              if line.split(':')[0] in ('Pss','Rss','Private_Dirty')}
    print(json.dumps(dict(stage=name, delta_ms=round((now-prev)*1000,3), modules=len(sys.modules), KiB=memory)))
    prev = time.perf_counter()
prev = time.perf_counter()
mark('stdlib')
import native_host, uvicorn
from app import entry, server, onboarding
mark('entry')
from app import catalog, dashboard, handoff_view
mark('read_views')
from app import db, models
mark('ORM_models')
import fastapi
mark('fastapi')
from app import main
mark('remaining_dispatch')
main.startup()
time.sleep(.1)
mark('started_plus_100ms')
main.shutdown()
mark('shutdown')
db.engine.clear_compiled_cache()
db.engine.dispose()
gc.collect()
mark('dispose_and_gc')
"""
if __name__ == "__main__":
    bundle = Payload(Path(sys.argv[1]))
    with TemporaryDirectory() as tmp:
        subprocess.run(bundle.flags + ["-c", PROBE, tmp], cwd=bundle.resources, check=True, timeout=25)
