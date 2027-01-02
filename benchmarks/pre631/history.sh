#!/bin/bash
set -eu
lab=$PWD
py=${PYTHON:?absolute interpreter path required}
export HOME=$lab/home TMPDIR=$lab/tmp WORKBENCH_DATA_DIR=$lab/data BOUNCE_SCAN_ENABLED=false DRY_RUN_EMAIL=true PYTHONDONTWRITEBYTECODE=1
export WB_TEST_RELEASE_PAYLOAD=$lab/release WB_TEST_NATIVE_PAYLOAD=$lab/check WB_TEST_ISOLATED_PAYLOAD=$lab/check WB_PREVIEW_PAYLOAD=$lab/preview
cd candidate
"$py" -I -B scripts/build_native.py --resources-only --host-python --output "$WB_TEST_RELEASE_PAYLOAD"
"$py" -I -B scripts/build_native.py --resources-only --host-python --isolated-check --output "$WB_TEST_ISOLATED_PAYLOAD"
"$py" -I -B ../old/scripts/build_native.py --resources-only --host-python --output "$WB_PREVIEW_PAYLOAD"
"$py" -B - <<'PY'
import unittest,sys
def tests(s):
    for t in s:
        if isinstance(t,unittest.TestSuite): yield from tests(t)
        else: yield t
alltests=list(tests(unittest.defaultTestLoader.discover("scripts","test_*.py")))
omit={'test_daily631.Daily.test_daily_route','test_daily_browser631.Visible.test_idle_visible_without_navigation'}
assert omit.issubset({t.id() for t in alltests})
suite=unittest.TestSuite(t for t in alltests if t.id() not in omit)
print("discovered",len(alltests),"excluded (covered on 631.1 only)",sorted(omit),flush=True)
sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
PY
