"""Estimate the cost of keeping an isolated light host during a disposable batch.
No IPC design or second owner of the queue. The retained host has a blank profile.
"""
from pathlib import Path
import sys, subprocess, json, time, os
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root), str(root/'benchmarks')]
from campaign.cold_plan import Measured, login, request
from p0_620.rules import BOOT

os.umask(0o077)
p = Measured(Path.cwd().parent/'payload')
with TemporaryDirectory(dir='/tmp') as tmp:
    profile = Path(tmp)/'empty'
    code = BOOT + 'import native_host; native_host.run(native_host.Path(sys.argv[3]))'
    with p.session(profile, ['-c', code, p.program, p.resources/'packages', profile]) as h:
        cookie = login(h)
        def record(name):
            print(json.dumps(dict(stage=name, elapsed=time.monotonic()-t, **p.snap())),flush=True)
        assert not json.loads(request(h,'/health',cookie)[2])['core']
        t = time.monotonic()
        record('before')
        with open('run.log','x') as log:
            subprocess.run([sys.executable, '-B', root/'benchmarks/campaign/trial.py',
                            '--headless-core', '--cost', '--exit-probe'],
                           stdout=log, stderr=subprocess.STDOUT, check=True)
        record('worker_exited')
        end = time.monotonic()
        for wait in (3,10,30,60):
            time.sleep(max(0,end+wait-time.monotonic()))
            record('idle'+str(wait))
        assert request(h,'/inbox',cookie)[0]==200
        assert not json.loads(request(h,'/health',cookie)[2])['core']
        record('inbox')
