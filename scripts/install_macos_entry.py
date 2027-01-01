"""Add a per-user Finder entry for the default isolated installation. Never opens it."""
import os
from pathlib import Path
import sys

BODY = '''#!/bin/sh
set -eu
root="$HOME/Library/Application Support/Workbench-6.1.0-RC"
url=http://127.0.0.1:18615
printf 'Workbench 6.1.0 RC · 演练模式\\n%s/inbox\\n按 Ctrl+C 退出工作台。\\n' "$url"
if [ "${1:-}" != "--no-browser" ]; then
  (
    for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
      if /usr/bin/curl -q --noproxy '*' -fsS --max-time 1 "$url/health" 2>/dev/null | /usr/bin/grep -q '"version":"6.1.0"'; then
        /usr/bin/open "$url/inbox"
        exit 0
      fi
      /bin/sleep 0.2
    done
  ) &
fi
exec "$root/Workbench.command"
'''


def install():
    if sys.platform != "darwin":
        raise SystemExit("This optional entry is for macOS")
    root = Path.home() / "Library/Application Support/Workbench-6.1.0-RC"
    if not (root / "Workbench.command").is_file() or not (root / "workbench-mcp").is_file():
        raise SystemExit("Install Workbench 6.1.0 RC first")
    app = Path.home() / "Applications" / "Workbench 6.1.0 RC.command"
    os.umask(0o077)
    app.parent.mkdir(exist_ok=True)
    with app.open("x", encoding="utf-8") as handle:
        handle.write(BODY)
    app.chmod(0o700)
    print(app)


if __name__ == "__main__":
    install()

