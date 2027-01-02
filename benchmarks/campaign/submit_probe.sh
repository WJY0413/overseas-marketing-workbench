#!/bin/sh
# Pass two isolated synthetic campaign labs. No scheduler, network, browser or real mailbox.
set -eu
umask 077
driver=$(cd "$(dirname "$0")" && pwd)
python=$(command -v python)
a=$(cd "$1" && pwd)
b=$(cd "$2" && pwd)
probe() {
    dir=$(mktemp -d "$1/submit.XXXXXXXX")
    cd "$dir"
    mkdir data wire
    "$python" -I -B - "$2" <<'PY'
from contextlib import closing
import sys
from pathlib import Path
import sqlite3

with closing(sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect("data/workbench.db")) as dst:
    assert src.execute("select count(*) from activity_records").fetchone() == (13689,)
    assert src.execute("select count(*) from sender_accounts where smtp_host='mock.invalid'").fetchone() == (4,)
    assert src.execute("select count(*) from queue_handoff_runs").fetchone() == (0,)
    src.backup(dst)
PY
    env -i PATH=/usr/bin:/bin HOME="$PWD" WORKBENCH_DATA_DIR="$PWD/data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false "$python" -I -S -B "$driver/serve.py" "$3"
}
probe "$a" "$a/seed/data/workbench.db" --prepare-submit
db="$PWD/data/workbench.db"
for root in "$a" "$b" "$b" "$a" "$a" "$b" "$b" "$a"; do
    probe "$root" "$db" --submit-only
done
