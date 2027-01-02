#!/bin/sh
# Isolated 630.1. No GUI. Optional separate copy, never overwrite.
set -eu
umask 077
test "$(uname -s)" = Darwin && test "$(uname -m)" = arm64 || exit 1
unset PYTHONPATH PYTHONHOME PYTHONOPTIMIZE
: "${BUILD_PY:?absolute path to the existing 3.12 build environment}"
: "${DRIVER_PY:?absolute path to 3.12 with existing psutil}"
case "$BUILD_PY" in /*) ;; *) exit 1;; esac
case "$DRIVER_PY" in /*) ;; *) exit 1;; esac
root=$(cd "$(dirname "$0")/../.." && pwd -P)
cd "$root"
case "${1-}" in
    "") ;;
    --install-check)
        target="$HOME/Applications/Workbench 6.3.0 630.1 Check.app"
        test -d "$HOME/Applications"
        if test -e "$target" || test -L "$target"; then
            echo "Refusing an existing application path" >&2
            exit 1
        fi ;;
    *) echo 'Expected no arguments or --install-check' >&2; exit 64 ;;
esac
xcrun --find swiftc
shasum -a 256 --quiet -c SHA256SUMS.txt
for py in "$BUILD_PY" "$DRIVER_PY"; do
    "$py" -I -B -c 'import platform,sys; assert sys.version_info[:2]==(3,12) and platform.machine()=="arm64"'
done
test "$#" -le 1 || exit 64
"$DRIVER_PY" -I -B -c 'import psutil'
lab=$(mktemp -d)
lab=$(cd "$lab" && pwd -P)
printf 'Synthetic results in %s\n' "$lab"
mkdir "$lab/home" "$lab/tmp" "$lab/run01" "$lab/seed"
export HOME="$lab/home" TMPDIR="$lab/tmp"
export WORKBENCH_DATA_DIR="$lab/test-data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false
bundle="$lab/Workbench.app"
"$BUILD_PY" -I -B scripts/build_native.py --isolated-check --host-python --output "$bundle" > "$lab/build.json"
"$BUILD_PY" -I -B scripts/verify_native_macos.py --isolated-check "$bundle" > "$lab/identity.json"
WB_TEST_NATIVE_PAYLOAD="$bundle" "$BUILD_PY" -B -m unittest -v scripts.test_native610 scripts.test_setup610 scripts.test_batch_planner scripts.test_queue_safety > "$lab/tests.txt" 2>&1
if test "${1-}" = --install-check; then
    # mv -n alone could nest the app inside an existing directory. copytree
    # atomically reserves a new destination, refusing any pre-existing name.
    "$BUILD_PY" -I -B -c 'import shutil,sys; shutil.copytree(*sys.argv[1:], symlinks=True)' "$bundle" "$target"
    /usr/bin/codesign --verify --strict "$target"
    "$BUILD_PY" -I -B scripts/verify_native_macos.py --isolated-check "$target" > "$lab/installed.json"
else
    target="$bundle"
fi
ln -s "$target" "$lab/payload"
driver="$root/benchmarks/campaign"
"$DRIVER_PY" -I -B "$driver/agent_idle.py" "$target" > "$lab/agent.json"
(
    cd "$lab/seed"
    env -i PATH=/usr/bin:/bin HOME="$PWD" WORKBENCH_DATA_DIR="$PWD/data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false "$DRIVER_PY" -I -S -B "$driver/fixture.py"
)
(
    cd "$lab/run01"
    "$DRIVER_PY" -B "$driver/trial.py" --cost --headless-core > run.log 2>&1
    "$DRIVER_PY" -B "$driver/audit.py" > audit.log
    "$DRIVER_PY" -I -B "$driver/cost.py" events.jsonl > summary.json
    "$DRIVER_PY" -I -B -c '
import json
from pathlib import Path
a = json.loads(Path("audit.json").read_text())
assert a["total"] == a["unique_to"] == a["unique_openings"] == 1000
assert all(a[k]==0 for k in ("external","missing","duplicate","failed_audits","delayed","reordered","diff_strict_abcd"))
assert json.loads(Path("summary.json").read_text())["host"]["system"] == "Darwin"
'
)
cat "$lab/identity.json" "$lab/run01/summary.json"
if test -f "$lab/installed.json"; then cat "$lab/installed.json"; fi
