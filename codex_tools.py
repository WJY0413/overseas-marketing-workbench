"""Install the selected Codex integrations for the current Windows user."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile
import tomllib
import json
import time

ROOT = Path(__file__).resolve().parent
NAME = "workbench-local"


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def skills():
    return sorted(p.parent for p in (ROOT / "skills").glob("*/SKILL.md"))


def differences(home):
    for source in skills():
        target = home / "skills" / source.name
        for file in source.rglob("*"):
            if file.is_file():
                other = target / file.relative_to(source)
                if not other.is_file() or file.read_bytes() != other.read_bytes():
                    yield source
                    break


def install_skills(home, backup):
    # Stage complete copies on the same volume before moving any installed Skill.
    target = home / "skills"
    target.mkdir(parents=True, exist_ok=True)
    changed = list(differences(home))
    with tempfile.TemporaryDirectory(dir=home) as directory:
        stage = Path(directory)
        for source in changed:
            shutil.copytree(source, stage / source.name)
        moved = []
        try:
            for source in changed:
                dest = target / source.name
                old = backup / source.name
                if dest.exists():
                    backup.mkdir(parents=True, exist_ok=True)
                    dest.rename(old)
                moved.append((dest, old))
                (stage / source.name).rename(dest)
        except OSError:
            for dest, old in reversed(moved):
                if dest.exists():
                    dest.rename(stage / dest.name)
                if old.exists():
                    old.rename(dest)
            raise


def register_mcp(home, backup):
    # Append only a new table. Preserve comments, other servers and existing custom registrations.
    path = home / "config.toml"
    before = path.read_bytes() if path.exists() else b""
    command = str(ROOT / "runtime/python.exe")
    args = ["-I", "-B", str(ROOT / "workbench_mcp.py")]
    config = tomllib.loads(before.decode("utf-8-sig"))
    existing = config.get("mcp_servers", {}).get(NAME)
    if existing is not None:
        if existing.get("command") == command and existing.get("args") == args and existing.get("enabled", True):
            return
        raise ValueError("Existing workbench-local MCP configuration differs. Review config.toml.")
    extra = f"\n[mcp_servers.{NAME}]\ncommand = {json.dumps(command)}\nargs = {json.dumps(args)}\n"
    after = before + extra.encode("utf-8")
    tomllib.loads(after.decode("utf-8-sig"))
    if path.exists():
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup / "config.toml")
    with tempfile.TemporaryDirectory(dir=home) as directory:
        temp = Path(directory) / "config.toml"
        temp.write_bytes(after)
        if (path.read_bytes() if path.exists() else b"") != before:
            raise ValueError("Codex configuration changed during setup. Retry.")
        temp.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--skills", action="store_true")
    parser.add_argument("--mcp", action="store_true")
    options = parser.parse_args()
    from desktop import verify_program
    verify_program(ROOT)
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    backup = home / "workbench-backups" / str(time.time_ns())
    if options.skills:
        install_skills(home, backup)
    if options.mcp:
        register_mcp(home, backup)
