set -euC
umask 077
py=/workspace/rc/bin/python
rt=$("$py" -I -B -c 'import sys; print(sys.base_prefix)')
bundle="$lab/Moved verified"
export WB_TEST_NATIVE_PAYLOAD="$bundle"
record() {
    test_name=$1
    shift
    echo "begin $test_name $(date -u +%FT%TZ)"
    rc=0
    "$@" >"$lab/$test_name.out" 2>"$lab/$test_name.err" || rc=$?
    echo "end $test_name $(date -u +%FT%TZ) exit_code=$rc"
    if [ "$rc" -ne 0 ]; then
        tail -32 "$lab/$test_name.err"
        exit "$rc"
    fi
}
record packed "$py" -I -B scripts/build_native.py --runtime "$rt" --resources-only --output "$lab/Precompiled"
mv "$lab/Precompiled" "$bundle"
record cache "$py" -B -I "$lab/check-move.py" "Moved verified"
(
 cd "$bundle/Contents/Resources"
 record counter ./runtime/bin/python3.12 -I -B -S "$lab/stdlib.py"
)
record final-native "$py" -B -m unittest -v scripts.test_native610
. /workspace/next/live/env
export HOME="$lab/home" XDG_CONFIG_HOME="$lab/home/conf" XDG_CACHE_HOME="$lab/home/cache"
record final-receipt python -B benchmarks/native_mail.py "$bundle"
