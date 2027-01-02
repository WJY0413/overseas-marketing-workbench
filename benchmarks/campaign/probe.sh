#!/bin/sh
# Separate 20-row diagnostics on an existing synthetic campaign lab.
set -eu
umask 077
driver=$(cd "$(dirname "$0")" && pwd)
python=$(command -v python)
cd "${1:?pass a synthetic run.sh lab}"
test -f seed/data/workbench.db && test -f payload/Contents/Resources/program/VERSION || exit 1
dir=$(mktemp -d "$PWD/probe.XXXXXXXX")
cd "$dir"
mkdir data wire
"$python" -I -B - <<'PY'
import sqlite3
from contextlib import closing
from pathlib import Path
seed = (Path.cwd().parent / "seed/data/workbench.db").as_uri() + "?mode=ro"
with closing(sqlite3.connect(seed, uri=True)) as src, closing(sqlite3.connect("data/workbench.db")) as dst:
    assert src.execute("select count(*) from email_drafts").fetchone() == (14363,)
    assert src.execute("select count(*) from sender_accounts where smtp_host='mock.invalid'").fetchone() == (4,)
    src.backup(dst)
PY
env -i PATH=/usr/bin:/bin HOME="$PWD" WORKBENCH_DATA_DIR="$PWD/data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false "$python" -I -S -B "$driver/serve.py" --profile20
