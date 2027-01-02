"""Use the existing locked RC3c container ONLY as a Python runtime. No image writes."""
from hashlib import sha256
import io
from pathlib import Path
import subprocess
import sys
import tarfile

from measure import SEED
from large_inbox import SEED as MAIL

IMAGE = "sha256:dad07910e6d10b55a95b481ffefabf38db8b8a5fe9916faea648758f76551b8d"
RUN = r"""
import hashlib, json, os, platform, shutil, sqlite3, subprocess, sys, tarfile, time
from pathlib import Path
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
os.umask(0o077)
assert os.getuid() == 10001 and platform.machine() == "x86_64"
root = Path("/profile")
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as files:
    files.extractall(root, filter="data")
env = dict(PATH=os.environ["PATH"], HOME=str(root), DRY_RUN_EMAIL="true", BOUNCE_SCAN_ENABLED="false",
           WORKBENCH_CONTAINER="1", WORKBENCH_INBOXES='{"sample":{"host":"invalid","username":"fixture"}}')
for label in ("n2", "n3"):
    src = root / label
    for cmd in (["app.views"], ["compileall","-q","app","desktop.py"]):
        subprocess.run([sys.executable,"-m",*cmd], cwd=src, env=env, check=True)
seed = root / "seed"
seed.mkdir()
subprocess.run([sys.executable, "-B", "-c", (root/"synthetic.py").read_text()], cwd=root/"n2",
               env=dict(env,WORKBENCH_DATA_DIR=str(seed)), check=True)
db = seed/"workbench.db"
with sqlite3.connect(db) as conn:
    assert conn.execute("PRAGMA wal_checkpoint(truncate)").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM inbox_headers").fetchone() == (10000,)
conn.close()
print(json.dumps(dict(platform=platform.platform(), python=platform.python_version(),
                      sha256=hashlib.sha256(db.read_bytes()).hexdigest(), pairs=6)), flush=True)

def get(path):
    c = HTTPConnection("127.0.0.1",8765,timeout=10)
    try:
        start = time.monotonic()
        c.request("GET", path)
        reply = c.getresponse()
        body = reply.read()
        assert reply.status == 200, (path, reply.status)
        return body, round((time.monotonic()-start)*1000,3)
    finally:
        c.close()

def mem(child):
    data = Path(f"/proc/{child.pid}/smaps_rollup").read_text().splitlines()
    return {r.split(":")[0]:int(r.split()[1]) for r in data if r.startswith(("Rss:", "Pss:"))}

for i in range(6):
    for label in (("n2","n3") if i%2==0 else ("n3","n2")):
        with TemporaryDirectory(dir=root) as profile:
            shutil.copyfile(db, Path(profile)/"workbench.db")
            child = subprocess.Popen([sys.executable,"-B","-m","app.server"], cwd=root/label,
                                     env=dict(env, WORKBENCH_DATA_DIR=profile))
            try:
                for _ in range(200):
                    try:
                        assert not json.loads(get("/health")[0])["core"]
                        break
                    except ConnectionRefusedError:
                        time.sleep(.05)
                else:
                    raise RuntimeError("No response")
                assert b"Synthetic mail 10000" in get("/inbox")[0]
                before = mem(child)
                data, first = get("/queue/handoff/status")
                assert json.loads(data)["status"] == "idle"
                repeat = get("/queue/handoff/status")[1]
                active = json.loads(get("/health")[0])["core"]
                after = mem(child)
                assert active == (label == "n2")
                rules = get("/rules")[1]
                after_rules = json.loads(get("/health")[0])["core"]
                sync_status = None if after_rules else get("/api/sync/bd-database/status")[1]
                assert json.loads(get("/health")[0])["core"]
                get("/inbox")
                back = mem(child)
            finally:
                child.terminate()
                rc = child.wait(timeout=15)
            assert rc in (0,-15)
            print(json.dumps(dict(pair=i+1, build=label, first_ms=first, repeat_ms=repeat,
                        first_rules_ms=rules, sync_status_ms=sync_status, core_after_rules=after_rules, core_after_status=active, before_KiB=before, after_KiB=after,
                        back_KiB=back, sigterm_return=rc)), flush=True)
"""


def archive(base):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, root in (("n2", base), ("n3", Path(__file__).resolve().parents[1])):
            for line in (root / "SHA256SUMS.txt").read_text().splitlines():
                digest, path = line.split("  ", 1)
                if not path.startswith("app/") and path not in ("desktop.py","VERSION","workbench_mcp.py"):
                    continue
                source = root / path
                assert source.resolve() == source and sha256(source.read_bytes()).hexdigest() == digest
                tar.add(source, arcname=name+"/"+path, recursive=False)
        f = tarfile.TarInfo("synthetic.py")
        code = (SEED + MAIL).encode()
        f.size = len(code)
        tar.addfile(f, io.BytesIO(code))
    return buf.getvalue()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    subprocess.run(["docker", "run", "--rm", "-i", "--pull=never", "--network", "none", "--read-only",
                    "--tmpfs", "/tmp:mode=1777,size=32m", "--tmpfs", "/profile:uid=10001,gid=10001,mode=0700,size=128m",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--pids-limit", "64",
                    IMAGE, "python", "-I", "-B", "-c", RUN], input=archive(Path(sys.argv[1]).resolve()),
                   check=True, timeout=180)
