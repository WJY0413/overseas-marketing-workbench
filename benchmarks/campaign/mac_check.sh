#!/bin/sh
# Isolated 610.9 only. No installation over an existing application.
set -eu
umask 077
test "$(uname -s)" = Darwin && test "$(uname -m)" = arm64 || exit 1
unset PYTHONPATH PYTHONHOME PYTHONOPTIMIZE
: "${BUILD_PY:?absolute path to the existing 3.12 build environment}"
: "${DRIVER_PY:?absolute path to 3.12 with existing psutil and Playwright WebKit}"
case "$BUILD_PY" in /*) ;; *) exit 1;; esac
case "$DRIVER_PY" in /*) ;; *) exit 1;; esac
root=$(cd "$(dirname "$0")/../.." && pwd -P)
cd "$root"
target="$HOME/Applications/Workbench 6.1.0 N6 Check.app"
test -d "$HOME/Applications"
if test -e "$target" || test -L "$target"; then
    echo "Refusing an existing application path" >&2
    exit 1
fi
xcrun --find swiftc
shasum -a 256 --quiet -c SHA256SUMS.txt
for py in "$BUILD_PY" "$DRIVER_PY"; do
    "$py" -I -B -c 'import platform,sys; assert sys.version_info[:2]==(3,12) and platform.machine()=="arm64"'
done
# Resolve the preinstalled browser before switching to a disposable home.
browser=$("$DRIVER_PY" -I -B -c '
import psutil
from pathlib import Path
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    path = Path(p.webkit.executable_path)
    assert path.is_file() and path.parent.name.startswith("webkit-")
    print(path.parent.parent)
')
lab=$(mktemp -d)
lab=$(cd "$lab" && pwd -P)
printf 'Synthetic results in %s\n' "$lab"
mkdir "$lab/home" "$lab/run01" "$lab/seed"
export HOME="$lab/home" PLAYWRIGHT_BROWSERS_PATH="$browser"
export WORKBENCH_DATA_DIR="$lab/test-data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false
bundle="$lab/Workbench.app"
"$BUILD_PY" -I -B scripts/build_native.py --isolated-check --host-python --output "$bundle" > "$lab/build.json"
"$BUILD_PY" -I -B scripts/verify_native_macos.py --isolated-check "$bundle" > "$lab/identity.json"
WB_TEST_NATIVE_PAYLOAD="$bundle" "$BUILD_PY" -B -m unittest -v scripts.test_native610 scripts.test_setup610 scripts.test_batch_planner scripts.test_queue_safety > "$lab/tests.txt" 2>&1
# mv -n alone could nest the app inside an existing directory. copytree
# atomically reserves a new destination, refusing any pre-existing name.
"$BUILD_PY" -I -B -c 'import shutil,sys; shutil.copytree(*sys.argv[1:], symlinks=True)' "$bundle" "$target"
/usr/bin/codesign --verify --strict "$target"
"$BUILD_PY" -I -B scripts/verify_native_macos.py --isolated-check "$target" > "$lab/installed.json"
ln -s "$target" "$lab/payload"
driver="$root/benchmarks/campaign"
(
    cd "$lab/seed"
    env -i PATH=/usr/bin:/bin HOME="$PWD" WORKBENCH_DATA_DIR="$PWD/data" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false "$DRIVER_PY" -I -S -B "$driver/fixture.py"
)
(
    cd "$lab/run01"
    "$DRIVER_PY" -B "$driver/trial.py" --cost > run.log 2>&1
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
cat "$lab/installed.json" "$lab/run01/summary.json"
