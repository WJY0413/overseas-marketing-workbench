# Run sh with the fixed N2 source as cwd on the same isolated Linux machine.
# Requires the existing locked runtime, system Playwright and local browsers.
set -euC
umask 077
test ! -e .env
sha256sum --quiet -c SHA256SUMS.txt
lab=$(mktemp -d /workspace/next/replay-setup-XXXXXX)
mkdir "$lab/home" "$lab/data" "$lab/tmp" "$lab/screens"
export HOME="$lab/home" TMPDIR="$lab/tmp" WORKBENCH_DATA_DIR="$lab/data"
export DRY_RUN_EMAIL=true PYTHONDONTWRITEBYTECODE=1 BOUNCE_SCAN_ENABLED=false
py=/workspace/rc/bin/python
rt=$("$py" -I -B -c 'import sys; print(sys.base_prefix)')
"$py" -I -B scripts/build_native.py --runtime "$rt" --resources-only --output "$lab/N2.stage"
mv "$lab/N2.stage" "$lab/N2"
suite() {
    name=$1
    shift
    rc=0
    env -i PATH="$PATH" HOME="$HOME" TMPDIR="$TMPDIR" LANG=C.UTF-8 WORKBENCH_DATA_DIR="$lab/data" \
        DRY_RUN_EMAIL=true PYTHONDONTWRITEBYTECODE=1 WB_TEST_NATIVE_PAYLOAD="$lab/N2" \
        "$py" -B -m unittest -v "$@" >"$lab/$name.txt" 2>&1 || rc=$?
    cat "$lab/$name.txt"
    echo "$name exit_code=$rc"
    test "$rc" = 0
}
suite native scripts.test_native610 scripts.test_setup610
suite shared scripts.test_mail610 scripts.test_inbox_live610 scripts.test_readpaths610 \
    scripts.test_catalog610 scripts.test_agent610 scripts.test_protocol610
queue=scripts.test_queue_safety.QueueSafetyTests
suite queue "$queue.test_dst_windows_use_the_first_real_opening_without_moving_backwards" \
    "$queue.test_dst_daily_window_respects_a_missing_opening_after_quota_reset" \
    "$queue.test_repeated_midnight_keeps_first_hour_sends_and_unresolved_attempts_in_quota" \
    "$queue.test_window_closing_during_login_defers_until_next_window" \
    "$queue.test_daily_limit_deferral_never_advances_future_schedules"
. /workspace/next/live/env
export HOME="$lab/home" XDG_CONFIG_HOME="$lab/home/conf" XDG_CACHE_HOME="$lab/home/cache"
python -B benchmarks/native_setup.py "$lab/N2" --screens "$lab/screens"
echo "$lab"
