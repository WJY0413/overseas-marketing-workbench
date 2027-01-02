#!/bin/bash
# From a clean, pinned Workbench checkout. No install, profile or signing credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
export GITHUB_WORKSPACE="$(pwd -P)"
test "$(uname -s)" = Darwin && test "$(uname -m)" = arm64 || exit 2
xcrun --find swiftc >/dev/null
export RUNNER_TEMP="$(mktemp -d /tmp/workbench-631.XXXXXXXX)"
trap 'rm -rf -- "$RUNNER_TEMP"' EXIT
out="$GITHUB_WORKSPACE/Workbench-6.3.1-631.2-macOS-arm64.zip"
if [[ -e "$out" || -L "$out" ]]; then echo "Choose a clean source folder." >&2; exit 2; fi
export HOME="$RUNNER_TEMP/home" PIP_CONFIG_FILE=/dev/null PIP_NO_CACHE_DIR=1
mkdir "$HOME"
curl -fsSL --retry 2 'https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-aarch64-apple-darwin-install_only_stripped.tar.gz' -o "$RUNNER_TEMP/runtime.tar.gz"
cd "$RUNNER_TEMP"
echo '608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255  runtime.tar.gz' | shasum -a 256 -c -
tar xzf runtime.tar.gz
py="$RUNNER_TEMP/python/bin/python3.12"
"$py" -I -m pip download --no-deps --only-binary=:all: -r "$GITHUB_WORKSPACE/requirements-py312.lock" -d wheels
(cd wheels && shasum -a 256 -c "$GITHUB_WORKSPACE/macos/arm64-wheels.sha256")
"$py" -I -m pip install --no-deps --no-index --find-links wheels -r "$GITHUB_WORKSPACE/requirements-py312.lock"
cd "$GITHUB_WORKSPACE"
export WB_TEST_RELEASE_PAYLOAD="$RUNNER_TEMP/Workbench.app" WB_TEST_ISOLATED_PAYLOAD="$RUNNER_TEMP/Check"
"$py" -I -B scripts/build_native.py --runtime "$RUNNER_TEMP/python" --output "$WB_TEST_RELEASE_PAYLOAD"
"$py" -I -B scripts/build_native.py --isolated-check --resources-only --host-python --output "$WB_TEST_ISOLATED_PAYLOAD"
"$py" -I -B scripts/verify_native_macos.py "$WB_TEST_RELEASE_PAYLOAD"
export WB_TEST_NATIVE_PAYLOAD="$WB_TEST_ISOLATED_PAYLOAD"
"$py" -B -m unittest -v scripts.test_release630 scripts.test_daily631.Daily.test_configure_four_restart_separate_mailboxes_disable_one scripts.test_native610.Native.test_no_ui_concurrent_calls_reuse_one_owner_and_lease scripts.test_native610.Native.test_contacts_stdio_and_hermes_read_only
if [[ -n "${WB_PREVIEW_SOURCE:-}" ]]; then
  export WB_PREVIEW_PAYLOAD="$RUNNER_TEMP/preview"
  "$py" -I -B "$WB_PREVIEW_SOURCE/scripts/build_native.py" --resources-only --host-python --output "$WB_PREVIEW_PAYLOAD"
  "$py" -B -m unittest -v scripts.test_daily631.Daily.test_offline_upgrade benchmarks.pre631.upgrade
fi
codesign --verify --strict "$WB_TEST_RELEASE_PAYLOAD"
ditto -c -k --keepParent "$WB_TEST_RELEASE_PAYLOAD" "$RUNNER_TEMP/packed.zip"
mkdir "$RUNNER_TEMP/relocated"
ditto -x -k "$RUNNER_TEMP/packed.zip" "$RUNNER_TEMP/relocated"
"$py" -I -B scripts/verify_native_macos.py "$RUNNER_TEMP/relocated/Workbench.app"
cp -n "$RUNNER_TEMP/packed.zip" "$out"
shasum -a 256 "$out"
