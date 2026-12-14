"""Embed the shipped file list in the uninstaller. Never recursively delete the install directory."""
from pathlib import Path
import sys

root = Path(sys.argv[1])
for name in ("Workbench.exe", ".env.example", "desktop.py", "app.sha256", "runtime/pythonw.exe"):
    if not (root / name).is_file():
        raise SystemExit(f"Missing payload file: {name}")

# Subdirectories follow their contents. RMDir leaves nonempty directories alone.
paths = sorted(root.rglob("*"), key=lambda p: (len(p.parts), p), reverse=True)
with Path("uninstall.files.nsh").open("w", encoding="utf-8") as out:
    for item in paths:
        relative = item.relative_to(root).as_posix()
        if item.is_symlink() or any(c in relative for c in '"?*\\\r\n'):
            raise SystemExit(f"Unexpected packaging path: {relative!r}")
        name = relative.replace("/", "\\").replace("$", "$$")
        command = "RMDir" if item.is_dir() else "Delete"
        print(f'{command} "$INSTDIR\\{name}"', file=out)
