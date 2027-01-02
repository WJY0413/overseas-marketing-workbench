#!/bin/sh
# Run against a newly staged Linux payload, in an empty private directory.
set -eu
umask 077
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
lab=$(mktemp -d)
printf 'Synthetic results in %s\n' "$lab"
python=$(command -v python)
cd "$lab"
mkdir seed run01 home
export HOME="$lab/home" XDG_CACHE_HOME="$lab/home/cache" XDG_CONFIG_HOME="$lab/home/conf"
unset PYTHONPATH PYTHONHOME PYTHONOPTIMIZE
"$python" -B "$root/scripts/build_native.py" --resources-only --host-python --isolated-check --output "$lab/payload"
(
    cd seed
    env -i PATH=/usr/bin:/bin HOME="$PWD" WORKBENCH_DATA_DIR="$PWD/data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false "$python" -I -S -B "$here/fixture.py"
)
cd run01
"$python" -B "$here/trial.py" "$@" > run.log 2>&1 || { tail -12 run.log; exit 1; }
"$python" -B "$here/audit.py"
