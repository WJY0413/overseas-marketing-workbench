#!/bin/bash
# Run from the pinned export, using an unshared empty compose project.
set -euo pipefail
arch=${1:?expected architecture}
export COMPOSE_PROJECT_NAME=wb631demo$$
docker compose config -q
if [[ -z "${IMAGE:-}" ]]; then
  docker compose build workbench
  IMAGE="$COMPOSE_PROJECT_NAME-workbench"
fi
docker image inspect --format '{{.Os}} {{.Architecture}} {{.Id}} {{.Size}}' "$IMAGE"
test "$(docker image inspect --format '{{.Architecture}}' "$IMAGE")" = "$arch"
# Same app, user, read-only filesystem, PID and capability restrictions as Compose.
# No network or published ports. The profile is unique to this test and removed on exit.
vol=$(docker volume create)
flags=(--pull=never --network none --read-only --tmpfs /tmp:mode=1777,size=32m --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 64)
id=""
cleanup() {
  if [[ -n "$id" ]]; then docker stop -t 90 "$id" >/dev/null; docker rm "$id" >/dev/null; fi
  docker volume rm "$vol" >/dev/null
}
trap cleanup EXIT
id=$(docker run -d "${flags[@]}" -v "$vol:/profile" "$IMAGE")
for pass in fresh reopen; do
  if [[ $pass == reopen ]]; then
    docker stop -t 90 "$id" >/dev/null
    test "$(docker inspect --format '{{.State.ExitCode}}' "$id")" = 0
    docker rm "$id" >/dev/null
    id=$(docker run -d "${flags[@]}" -v "$vol:/profile" "$IMAGE")
  fi
  docker exec -i "$id" python -B - "$pass" <<'PY'
import os,sys,time,json,urllib.request
from pathlib import Path
assert os.getuid()==os.getgid()==10001 and os.environ["DRY_RUN_EMAIL"]=="true"
print(sys.argv[1],sys.version.split()[0],os.uname().machine,'uid',os.getuid(),'dry_run',os.environ['DRY_RUN_EMAIL'])
def read(path):
    with urllib.request.urlopen('http://127.0.0.1:8765'+path,timeout=20) as r:
        assert r.status==200
        result=r.read()
        print(path, r.status, len(result))
        return result
for _ in range(150):
    try:
        state=json.loads(read('/health'))
        break
    except OSError:
        time.sleep(.1)
else: raise RuntimeError('not ready')
assert state['version']=='6.3.1' and state['status']=='ok',state
for path in ('/inbox','/address-book','/crm?library=dealer','/send-records','/templates','/settings','/queue/handoff/status'):
    assert read(path)
assert Path('/profile/workbench.db').stat().st_size
import sqlite3
with sqlite3.connect("file:/profile/workbench.db?mode=ro",uri=True) as db:
    assert db.execute('pragma integrity_check').fetchall()==[('ok',)]
    assert db.execute('select count(*) from activity_records').fetchone()==(0,)
    print('profile intact, 0 deliveries')
PY
done
docker exec "$id" python -m pip check
docker run -i --rm "${flags[@]}" --tmpfs /profile:uid=10001,gid=10001,mode=0700 "$IMAGE" python -B - -v \
  QueueSafetyTests.test_normal_frozen_queue_sends_once \
  QueueSafetyTests.test_valid_attachment_reaches_fake_smtp \
  QueueSafetyTests.test_unknown_delivery_is_not_automatically_retried \
  QueueSafetyTests.test_dry_run_manual_processing_never_calls_transport <scripts/test_queue_safety.py
