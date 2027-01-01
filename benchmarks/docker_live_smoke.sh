#!/bin/bash
# Run only against the isolated RC3c Docker daemon image. No named volumes.
set -euo pipefail
image=sha256:dad07910e6d10b55a95b481ffefabf38db8b8a5fe9916faea648758f76551b8d
flags=(--pull=never --rm --network none --read-only --tmpfs /tmp:mode=1777,size=32m --tmpfs /profile:uid=10001,gid=10001,mode=0700 --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 64)
id=$(docker run -d "${flags[@]}" "$image")
trap 'docker stop -t 60 "$id" >/dev/null' EXIT
docker inspect --format '{{.Image}} {{.Path}} {{.Args}} read_only={{.HostConfig.ReadonlyRootfs}} net={{.HostConfig.NetworkMode}}' "$id"
docker exec -i "$id" python - <<'PY'
import json, os, sys, time, urllib.request
from pathlib import Path
assert os.getuid() == os.getgid() == 10001
assert os.environ['DRY_RUN_EMAIL'] == 'true' and Path.cwd() == Path('/profile')
assert Path('/opt/workbench/VERSION').read_text().strip() == '6.1.0'
print('6.1.0',sys.version.split()[0],os.getuid(),Path.cwd(),'dry-run default')
def read(path):
    with urllib.request.urlopen('http://127.0.0.1:8765'+path,timeout=6) as r:
        assert r.status == 200
        data = r.read()
        print(path, r.status, data.decode() if path=='/health' else len(data))
        return json.loads(data) if path=='/health' else data
for _ in range(100):
    try:
        state=read('/health')
        break
    except OSError:
        time.sleep(.1)
else: raise TimeoutError('health')
assert state['status']=='ok' and not state['core']
from app.views import ui
def fail(*a,**kw): raise ValueError('cache missing')
env=ui().env
env.compile=fail
for view in ['crm','inbox','_nav','send_records','_mail','index']:
    env.get_template(view+'.html')
print('read-only compiled views OK')
for path in ['/inbox','/address-book','/crm?library=dealer','/send-records']:
    assert read(path)
assert not read('/health')['core']
assert read('/templates')
assert read('/health')['core']
print('empty profile smoke passed')
PY
docker exec "$id" python -m pip check
# Supply only the test harness on stdin. All application imports come from this image.
docker run -i "${flags[@]}" "$image" python -B - -v \
    QueueSafetyTests.test_normal_frozen_queue_sends_once \
    QueueSafetyTests.test_valid_attachment_reaches_fake_smtp \
    QueueSafetyTests.test_unknown_delivery_is_not_automatically_retried \
    QueueSafetyTests.test_dry_run_manual_processing_never_calls_transport \
    < "${1:?path to pinned RC3c}/scripts/test_queue_safety.py"
