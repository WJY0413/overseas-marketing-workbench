# From a clean N3 checkout in the same isolated Linux lab with the prior commits fetched.
set -euC
umask 077
test ! -e .env
sha256sum --quiet -c SHA256SUMS.txt
py=/workspace/rc/bin/python
lab=$(mktemp -d /workspace/next/resident-replay-XXXXXX)
mkdir "$lab/home" "$lab/tmp" "$lab/data" "$lab/base"
export HOME="$lab/home" TMPDIR="$lab/tmp" WORKBENCH_DATA_DIR="$lab/data"
export DRY_RUN_EMAIL=true BOUNCE_SCAN_ENABLED=false PYTHONDONTWRITEBYTECODE=1
git archive 945c29c64c828aef5b8067678e6701788187fa17 | tar -xf - -C "$lab/base"
(cd "$lab/base" && sha256sum --quiet -c SHA256SUMS.txt)
for name in n2 n3; do
    source="$PWD"
    if test "$name" = n2; then source="$lab/base"; fi
    "$py" -I -B "$source/scripts/build_native.py" --resources-only --host-python \
        --output "$lab/$name" >"$lab/$name-build.txt" 2>&1
done
"$py" -I -B scripts/build_native.py --resources-only --host-python --isolated-check \
    --output "$lab/check" >"$lab/check-build.txt" 2>&1
python -B benchmarks/results/resident/identity.py "$lab"
echo "$lab"
WB_FIXTURE_PYTHON="$py" python -B benchmarks/resident.py "$lab" > "$lab/pairs.jsonl" 2>"$lab/pairs.err"
python -B benchmarks/resident.py --report "$lab/pairs.jsonl" >"$lab/summary.txt"
sh benchmarks/resident-checks.sh "$lab" > "$lab/checks.txt" 2>&1
cat "$lab/summary.txt" "$lab/checks.txt"
# Existing local runtime only. The driver never builds, pulls or exposes a port.
python -B benchmarks/resident_docker.py "$lab/base" >"$lab/docker.jsonl" 2>"$lab/docker.err"
python -B benchmarks/results/resident/contrast.py "$lab"
