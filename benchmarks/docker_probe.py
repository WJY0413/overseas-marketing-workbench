"""Run matching new processes in two isolated, already-built images. Host: Python 3.12."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

# Reuse the read-only 6.1 meter and its psutil in /driver. No production volumes.
CHILD = r"""
import os,sys,json,socket,time,subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
sys.path.insert(0,'/driver')
import psutil
from measure import get,measure,SEED,LAUNCH
tracer=__TRACER__
with TemporaryDirectory() as home:
    env=dict(PATH=os.environ["PATH"],HOME=home,PYTHONPATH="/opt/workbench",WORKBENCH_DATA_DIR=home,
             DRY_RUN_EMAIL="true",BOUNCE_SCAN_ENABLED="false",PYTHONNOUSERSITE="1")
    subprocess.run([sys.executable,"-c",SEED],env=env,cwd=home,check=True)
    if __REDUCE__:
        env['PYTHONNODEBUGRANGES']='1'
    print('ready',flush=True)
    for line in sys.stdin:
        mode=line.strip()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        start=time.monotonic()
        proc=subprocess.Popen([sys.executable,"-c",(tracer if mode=='trace' else '')+LAUNCH,str(port)],
                               cwd=home,env=env,stdout=subprocess.PIPE,text=True)
        try:
            for _ in range(1500):
                try:
                    get(port,'/health')
                    break
                except OSError:
                    if proc.poll() is not None:raise
                    time.sleep(.005)
            child=psutil.Process(proc.pid)
            def stats():
                m=measure(child)
                return {k:m[k] for k in ('rss','pss','cpu_ms','threads','peak_rss')}
            result={'ready_ms':round(1000*(time.monotonic()-start),3),'ready':stats(),'path':{}}
            paths=['/','/inbox','/address-book','/crm?library=dealer','/send-records','/templates','/settings','/planner']
            if mode=='direct':
                paths.remove('/templates')
                paths.insert(0,'/templates')
            for path in paths:
                ms,n=get(port,path)
                result['path'][path]=dict(ms=ms,bytes=n,**stats())
                if path=='/templates':
                    result['repeat_ms']=[get(port,path)[0] for _ in range(3)]
            result["total_ms"]=round(sum(r["ms"] for r in result['path'].values()),3)
            result["full"]=stats()
            time.sleep(.5)
            result["settled"]=stats()
        finally:
            proc.terminate()
            log=proc.communicate(timeout=15)[0]
            assert 'blocked connect' not in log
        if mode=='trace':result['imports']=[json.loads(x) for x in log.splitlines()]
        print(json.dumps(result),flush=True)
"""
TRACER = r"""
import time,importlib.machinery as machinery,json
loader=machinery.SourceFileLoader
execute=loader.exec_module
def rss():
    with open('/proc/self/statm') as f:return int(f.read().split()[1])*4096
def traced(self,module):
    name=module.__name__
    if name not in ('uvicorn','anyio','asyncio','app.entry','app.server','app.main','starlette','jinja2',
        'sqlmodel','sqlalchemy','fastapi','pydantic','pydantic_core','app.models','app.scheduler',
        'app.seed','app.db','app.services.queue','email_validator','app.services.importer',
        'app.services.signatures','app.services.mailer','app.services.reports','app.services.no_go_companies',
        'app.services.email_quality','cryptography','dns','pydantic.v1'):
        return execute(self,module)
    m=rss()
    t=time.monotonic()
    execute(self,module)
    print(json.dumps([name,round(1000*(time.monotonic()-t),3),rss()-m]),flush=True)
    if name=='app.main':
        orig=module.startup
        def start():
            m=rss()
            t=time.monotonic()
            orig()
            print(json.dumps(['startup',round(1000*(time.monotonic()-t),3),rss()-m]),flush=True)
        module.startup=start
loader.exec_module=traced
"""


def compare(args):
    driver = Path(args.driver).resolve()
    assert (driver / "measure.py").is_file()
    images = [args.before, args.after]
    targets = [
        json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]
        for tag in images
    ]
    sessions = []
    result = {"images": [{"id": t["Id"], "bytes": t["Size"]} for t in targets]}
    try:
        result["reduced_ranges_in_after"] = args.reduced_ranges
        for index, image in enumerate(targets):
            cmd = [
                "docker",
                "run",
                "--pull=never",
                "--rm",
                "-i",
                "--network",
                "none",
                "--read-only",
                "--tmpfs",
                "/tmp:mode=1777,size=96m",
                "--tmpfs",
                "/profile:uid=10001,gid=10001,mode=0700",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "64",
                "-v",
                str(driver) + ":/driver:ro",
                image["Id"],
                "python",
                "-c",
                CHILD.replace("__TRACER__", repr(TRACER)).replace(
                    "__REDUCE__", str(index == 1 and args.reduced_ranges)
                ),
            ]
            c = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
            )
            sessions.append(c)
            assert c.stdout.readline().strip() == "ready"
        for mode in ["sequence", "direct", "trace"]:
            result[mode] = []
            for i in range(args.pairs if mode != "trace" else 1):
                pair = {}
                for j in [i % 2, 1 - i % 2]:
                    c = sessions[j]
                    c.stdin.write(mode + "\n")
                    c.stdin.flush()
                    pair[("before", "after")[j]] = json.loads(c.stdout.readline())
                result[mode].append(pair)
                print(
                    mode,
                    i + 1,
                    *[pair[k]["path"]["/templates"]["ms"] for k in ("before", "after")],
                    file=sys.stderr,
                    flush=True,
                )
    finally:
        for c in sessions:
            c.stdin.close()
            c.wait(30)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--driver", required=True)
    ap.add_argument("--pairs", type=int, default=5)
    ap.add_argument(
        "--reduced-ranges",
        action="store_true",
        help="Limit code location information in after processes only",
    )
    compare(ap.parse_args())
