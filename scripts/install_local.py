"""Build a new per-user installation. Does not register services or edit agent settings."""

import argparse
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import venv

from build_hermes import build

ROOT = Path(__file__).resolve().parents[1]
LAUNCH = """#!/bin/sh
set -eu
umask 077
cd -- "$(dirname -- "$0")"
root="$PWD"
cd profile
exec /usr/bin/env -i HOME="$root/profile" PATH="/usr/bin:/bin:/usr/sbin:/sbin" \\
    PYTHONPATH="$root/program" PYTHONNOUSERSITE=1 WORKBENCH_DATA_DIR="$root/profile/data" \\
    WORKBENCH_PORT=18615 PUBLIC_BASE_URL=http://127.0.0.1:18615 DRY_RUN_EMAIL=true \\
    WORKBENCH_AGENT_TOKEN="$(cat "$root/profile/.agent-token")" WORKBENCH_AGENT_WRITE=false \\
    "$root/runtime/bin/python" {command}
"""


def install(dest, wheelhouse=None):
    if sys.platform not in ("darwin", "linux") or sys.version_info[:2] != (3, 12):
        raise SystemExit("Use native Python 3.12 on macOS or Linux")
    if not dest.is_absolute() or dest.exists() or dest.is_symlink():
        raise SystemExit("Choose a new absolute path. No files were overwritten.")
    os.umask(0o077)
    dest.mkdir(parents=True, exist_ok=False)
    program = dest / "program"
    profile = dest / "profile"
    (profile / "data").mkdir(parents=True)
    (profile / ".agent-token").write_text(secrets.token_hex(32) + "\n")
    for line in (ROOT / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        if not name.startswith("app/") and name not in (
            "VERSION",
            "desktop.py",
            "workbench_mcp.py",
            "requirements-py312.lock",
            "app/agent_client.py",
            "plugins/workbench/__init__.py",
            "plugins/workbench/plugin.yaml",
        ):
            continue
        source = ROOT / name
        if (
            ".." in Path(name).parts
            or source.is_symlink()
            or hashlib.sha256(source.read_bytes()).hexdigest() != digest
        ):
            raise SystemExit("Unexpected source: " + name)
        if not name.startswith("plugins/"):
            target = program / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    if (program / "VERSION").read_text().strip() != "6.3.0":
        raise SystemExit("Unexpected release")
    venv.create(dest / "runtime", with_pip=True)
    python = dest / "runtime" / "bin" / "python"
    pip = [python, "-I", "-m", "pip", "--disable-pip-version-check"]
    options = ["--no-index", "--find-links", wheelhouse] if wheelhouse else []
    subprocess.run(
        [
            *pip,
            "install",
            "--only-binary=:all:",
            *options,
            "-r",
            program / "requirements-py312.lock",
        ],
        check=True,
    )
    subprocess.run([*pip, "check"], check=True)
    subprocess.run([python, "-I", "-m", "compileall", "-q", program], check=True)
    subprocess.run([python, "-I", program / "app" / "views.py"], check=True)
    build(dest / "staged" / "workbench")
    for filename, command in [
        ("Workbench.command", "-P -m app.server"),
        ("workbench-mcp", '-I -B "$root/program/workbench_mcp.py"'),
    ]:
        path = dest / filename
        path.write_text(LAUNCH.format(command=command), encoding="utf-8")
        path.chmod(0o700)
    print("Installed with no running services in", dest)
    print("Use Workbench.command and open http://127.0.0.1:18615/inbox")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.home() / "Library" / "Application Support" / "Workbench-6.1.0-RC"
        if sys.platform == "darwin"
        else Path.home() / ".local" / "opt" / "Workbench-6.1.0-RC",
    )
    parser.add_argument("--wheelhouse", type=Path)
    opts = parser.parse_args()
    install(opts.root, opts.wheelhouse)
