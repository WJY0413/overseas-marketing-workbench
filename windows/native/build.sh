#!/bin/sh
# Hash exact release bytes. Neither app.sha256 nor Workbench.exe belongs in the manifest.
set -eu
if [ "$#" != 1 ]; then echo "Usage: sh build.sh /path/to/app.sha256" >&2; exit 2; fi
input=$(realpath "$1")
cd "$(dirname "$0")"
tools=${TOOLS_DIR:-$PWD/build}
mkdir -p build home cache tmp
export HOME="$PWD/home" XDG_CACHE_HOME="$PWD/cache" TMPDIR="$PWD/tmp" PYTHONDONTWRITEBYTECODE=1
export ZIG_LOCAL_CACHE_DIR="$PWD/cache/zig-local" ZIG_GLOBAL_CACHE_DIR="$PWD/cache/zig-global"
export PATH="$tools/ziglang:$PATH"
python - "$input" <<'PY'
from pathlib import Path
import sys, hashlib
m = Path(sys.argv[1])
if m.name != 'app.sha256':
    sys.exit('Expected app.sha256')
with Path('build/checks.h').open('w') as header:
    for key,path in [('manifest',m),('entry',m.with_name('desktop.py'))]:
        data = path.read_bytes()
        if not data:
            sys.exit(f'{path.name} must not be empty')
        digest = hashlib.sha256(data)
        print(path.name,digest.hexdigest())
        print('static const BYTE '+key+'_hash[32] = {' + ','.join(map(str,digest.digest()))+'};',file=header)
PY
python make_resources.py
zig cc -target x86_64-windows-gnu -Oz -fno-stack-protector -Ibuild -Wall -Werror -c source/launcher.c -o build/launcher.o
zig cc -target x86_64-windows-gnu -nostdlib -s -Wl,--entry,wWinMainCRTStartup -Wl,--subsystem,windows -o build/Workbench.exe build/launcher.o build/workbench.res -lkernel32 -luser32 -lbcrypt
PYTHONPATH="$tools" python verify.py "$input" build/Workbench.exe
cp build/Workbench.exe Workbench.exe
