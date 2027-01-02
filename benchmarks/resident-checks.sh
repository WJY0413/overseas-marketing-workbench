# Run from a checked-out N3 candidate. Input is an isolated laboratory containing n3.
set -euC
umask 077
lab=${1:?expected absolute scratch directory}
py=/workspace/rc/bin/python
test ! -e .env
test -f "$lab/n3/Contents/Info.plist"
export HOME="$lab/home" TMPDIR="$lab/tmp" DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false
export WORKBENCH_DATA_DIR="$lab/data" PYTHONDONTWRITEBYTECODE=1
record() {
    file=$1
    shift
    rc=0
    "$@" >"$lab/$file" 2>"$lab/$file.err" || rc=$?
    printf '%s exit_code=%s\n' "$file" "$rc"
    if test "$rc" != 0; then tail -30 "$lab/$file.err"; return "$rc"; fi
}
suite() {
    name=$1
    shift
    record "$name" env -i PATH="$PATH" HOME="$HOME" TMPDIR="$TMPDIR" LANG=C.UTF-8 WORKBENCH_DATA_DIR="$lab/data" \
        DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false PYTHONDONTWRITEBYTECODE=1 WB_TEST_NATIVE_PAYLOAD="$lab/n3" \
        "$py" -B -m unittest -v "$@"
}
record imports.jsonl python -B benchmarks/resident_imports.py "$lab/n3"
suite native scripts.test_native610 scripts.test_setup610
suite shared scripts.test_mail610 scripts.test_inbox_live610 scripts.test_readpaths610 \
    scripts.test_catalog610 scripts.test_agent610 scripts.test_protocol610
suite queue scripts.test_queue_safety
. /workspace/next/live/env
export HOME="$lab/home" XDG_CONFIG_HOME="$lab/home/conf" XDG_CACHE_HOME="$lab/home/cache"
record setup.jsonl python -B benchmarks/native_setup.py "$lab/n3"
record receipt.jsonl python -B benchmarks/native_mail.py "$lab/n3"
record views.jsonl python -B benchmarks/live_views.py "$py" "$PWD"
record browser.jsonl python -B benchmarks/resident_ui.py "$lab/n3"
