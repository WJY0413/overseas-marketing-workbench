"""Stage the locked core offline or create a new macOS AppKit bundle. Never install."""

import argparse
import base64
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = {"desktop.py", "workbench_mcp.py", "VERSION", "requirements-py312.lock"}
NATIVE = {"LICENSE", "macos/Workbench.swift", "macos/native_host.py", "scripts/build_native.py",
          "plugins/workbench/__init__.py", "plugins/workbench/plugin.yaml"}


def sources():
    files = {}
    for line in (ROOT / "SHA256SUMS.txt").read_text().splitlines():
        sha, name = line.split("  ", 1)
        if name not in PROGRAM | NATIVE and not name.startswith(("app/", "skills/")):
            continue
        p = ROOT / name
        if (".." in Path(name).parts or p.resolve() != p
                or hashlib.sha256(p.read_bytes()).hexdigest() != sha):
            raise ValueError("Source checksum mismatch " + name)
        files[name] = p
    if (not (PROGRAM | NATIVE) <= files.keys() or "app/entry.py" not in files
            or files["VERSION"].read_text().strip() != "6.3.1"):
        raise ValueError("Expected complete 6.3.1 sources")
    return files


def packages(target):
    # Copy only the RECORD entries of locked distributions. No pip, build venv,
    # generated scripts, direct_url metadata, user site or unrelated test tools.
    count = 0
    for line in (ROOT / "requirements-py312.lock").read_text().splitlines():
        name, version = line.split("==")
        dist = metadata.distribution(name)
        if dist.version != version or not dist.files:
            raise ValueError("Wrong installed version or missing RECORD for " + name)
        count += 1
        for f in dist.files:
            if ({"..", "__pycache__", "test", "tests"} & set(f.parts) or f.suffix in (".pyc", ".pth")
                    or f.name in ("direct_url.json", "RECORD", "REQUESTED", "INSTALLER")):
                continue
            if f.is_absolute() or not f.hash or f.hash.mode != "sha256":
                raise ValueError("Unverified package file " + str(f))
            src = Path(f.locate())
            if src.is_symlink() or not src.resolve().is_relative_to(Path(dist.locate_file("")).resolve()):
                raise ValueError("Unexpected package link")
            data = src.read_bytes()
            checksum = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            if checksum != f.hash.value:
                raise ValueError("Package file mismatch " + str(f))
            dest = target / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(data)
    return count


def embedded(home, destination):
    # Accept only a trusted, clean, relocatable CPython install tree supplied by the builder.
    if not home.is_absolute() or (home / "pyvenv.cfg").exists():
        raise ValueError("Expected an absolute standalone Python home, not a venv")
    home = home.resolve()
    items = [Path("bin/python3.12"), Path("lib/python3.12")]
    items.extend(p.relative_to(home) for p in (home / "lib").glob("*.dylib"))
    items.extend(p.relative_to(home) for p in home.glob("LICENSE*") if p.is_file())
    for item in items:
        src = home / item
        paths = src.rglob("*") if src.is_dir() else [src]
        for path in paths:
            if {"site-packages", "__pycache__"} & set(path.relative_to(home).parts):
                continue
            if not path.resolve().is_relative_to(home) or (path.is_symlink() and path.is_dir()):
                raise ValueError("External link in runtime")
            if path.is_dir():
                continue
            out = destination / path.relative_to(home)
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, out)
    return destination / "bin/python3.12"


def run(argv, **kwargs):
    subprocess.run(argv, check=True, **kwargs)


def icon(program, resources):
    with tempfile.TemporaryDirectory() as work:
        iconset = Path(work) / "Workbench.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for multiplier, suffix in ((1, ""), (2, "@2x")):
                width = str(size * multiplier)
                run(["/usr/bin/sips", "-z", width, width, program / "app/static/workbench.png",
                     "--out", iconset / f"icon_{size}x{size}{suffix}.png"], stdout=subprocess.DEVNULL)
        run(["/usr/bin/iconutil", "-c", "icns", iconset, "-o", resources / "Workbench.icns"])


def stage(target, runtime=None, resources_only=False, isolated_check=False):
    if sys.version_info[:2] != (3, 12):
        raise ValueError("Use the locked Python 3.12 environment")
    if not resources_only and (sys.platform != "darwin" or target.suffix != ".app"):
        raise ValueError("An actual .app requires macOS and Apple command line tools")
    if resources_only and target.suffix == ".app":
        raise ValueError("Staging output must not masquerade as an app")
    if not target.is_absolute() or target.is_symlink() or target.exists():
        raise ValueError("Choose a new absolute path")
    files = sources()
    os.umask(0o077)
    target.mkdir(parents=True, exist_ok=False)
    contents = target / "Contents"
    resources = contents / "Resources"
    program = resources / "program"
    vendor = resources / "packages"
    program.mkdir(parents=True)
    for name, src in files.items():
        if name.startswith("skills/"):
            dest = resources / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        elif name in PROGRAM or name.startswith("app/"):
            dest = program / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
    shutil.copyfile(files["macos/native_host.py"], program / "native_host.py")
    # The plugin stays inside the bundle for explicit registration. No host edits.
    shutil.copyfile(files["LICENSE"], resources / "LICENSE")
    plugin = resources / "integrations/workbench"
    plugin.mkdir(parents=True)
    for name in ("plugins/workbench/__init__.py", "plugins/workbench/plugin.yaml", "app/agent_client.py"):
        shutil.copyfile(files[name], plugin / Path(name).name)
    count = packages(vendor)
    python = (embedded(runtime, resources / "runtime") if runtime
              else Path(sys._base_executable).resolve())
    if not python.is_absolute() or not python.is_file():
        raise ValueError("Missing Python")
    flags = [python, "-I", "-S", "-B"]
    check = """
import sys, pathlib, ssl, sqlite3
base = pathlib.Path(sys.argv[1])
if sys.version_info[:2] != (3, 12):
    raise SystemExit('Interpreter mismatch')
if sys.argv[2] == 'embedded' and pathlib.Path(sys.base_prefix).resolve() != (base / 'runtime').resolve():
    raise SystemExit('Non-relocatable interpreter')
sys.path[:0] = [str(base/'program'), str(base/'packages')]
import native_host, desktop, uvicorn, app.entry, app.services.idle, imapclient, sqlalchemy, sqlmodel, fastapi, cryptography, lxml.etree, docx
from cryptography.fernet import Fernet
from app.version import APP_VERSION
if APP_VERSION != '6.3.1':
    raise SystemExit('Wrong version')
if sys.argv[2] == 'embedded':
    # The signed app runs with -B. Build bytecode only for standard library
    # modules actually imported by this package check, never the host runtime.
    import py_compile
    stdlib = (base / 'runtime/lib/python3.12').resolve()
    for module in tuple(sys.modules.values()):
        source = getattr(module, '__file__', None)
        if not source or not source.endswith('.py'):
            continue
        path = pathlib.Path(source).resolve()
        if path.is_relative_to(stdlib) and path.is_file():
            py_compile.compile(str(path), dfile='Workbench/runtime/lib/python3.12/' +
                               path.relative_to(stdlib).as_posix(), doraise=True)
"""
    mode = "embedded" if runtime else "external"
    run([*flags, "-c", check, resources, mode], cwd=resources)
    run([*flags, "-m", "compileall", "-q", "-s", str(resources), "-p", "Workbench",
         str(program), str(vendor)], cwd=resources)
    run([*flags, "-c", "import sys,runpy; sys.path.insert(0,'packages'); runpy.run_path('program/app/views.py',run_name='__main__')"],
        cwd=resources)
    run([*flags, "-c", "import sys; sys.path[:0]=sys.argv[1:]; "
         "from app.first_catalog import compile_defaults; compile_defaults()", program, vendor],
        cwd=resources)
    meta = dict(CFBundleExecutable="Workbench", CFBundleName="Workbench", CFBundleDisplayName="Workbench",
                CFBundlePackageType="APPL", CFBundleIdentifier="local.workbench.mail.native",
                CFBundleShortVersionString="6.3.1", CFBundleVersion="631.2",
                CFBundleDevelopmentRegion="zh_CN", LSMinimumSystemVersion="13.0",
                NSHighResolutionCapable=True, NSPrincipalClass="NSApplication",
                CFBundleIconFile="Workbench.icns", NSAppTransportSecurity={"NSAllowsLocalNetworking": True},
                WorkbenchInterpreter="embedded" if runtime else str(python))
    if isolated_check:
        meta["CFBundleIdentifier"] = "local.workbench.mail.native.n631check"
    (contents / "Info.plist").write_bytes(plistlib.dumps(meta))
    if not resources_only:
        binary = contents / "MacOS/Workbench"
        binary.parent.mkdir()
        icon(program, resources)
        arch = platform.machine()
        if arch not in ("arm64", "x86_64"):
            raise ValueError("Unsupported architecture")
        run(["/usr/bin/xcrun", "swiftc", "-swift-version", "5", "-parse-as-library",
             "-target", arch+"-apple-macosx13.0", "-O", "-framework", "AppKit", "-framework",
             "WebKit", files["macos/Workbench.swift"], "-o", binary])
        run(["/usr/bin/plutil", "-lint", contents / "Info.plist"])
        # arm64 linkers may already have applied a linker signature to this new binary.
        run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", target])
        run(["/usr/bin/codesign", "--verify", "--strict", target])
    return dict(mode=mode, resources_only=resources_only, locked_distributions=count,
                source_files=len(files), version=meta["CFBundleShortVersionString"],
                files=sum(p.is_file() for p in target.rglob("*")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--runtime", type=Path, help="Existing relocatable CPython 3.12 install root")
    group.add_argument("--host-python", action="store_true", help="Local-only build, retain base Python path")
    parser.add_argument("--resources-only", action="store_true", help="No Swift, signing, install or launch")
    parser.add_argument("--isolated-check", action="store_true", help="Build with a separate 6.3.1 test identity and profile")
    args = parser.parse_args()
    print(json.dumps(stage(args.output, args.runtime, args.resources_only, args.isolated_check), sort_keys=True))
