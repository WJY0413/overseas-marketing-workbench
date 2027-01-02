"""Check the source set actually present in both payloads, excluding generated caches."""
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tarfile
import io

lab = Path(sys.argv[1])
for stage, commit, bundle in (
    ("n2", "945c29c64c828aef5b8067678e6701788187fa17", "local.workbench.mail.native.rc"),
    ("n3", "eff9b64c2b2e1d9b8ec5c4b44d09b8d13e0fdd91", "local.workbench.mail.native.rc"),
    ("check", "eff9b64c2b2e1d9b8ec5c4b44d09b8d13e0fdd91", "local.workbench.mail.native.rc.n3check"),
):
    root = lab / stage / "Contents"
    info = plistlib.loads((root / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == bundle
    program = root / "Resources/program"
    files = {str(p.relative_to(program)):sha256(p.read_bytes()).hexdigest()
             for p in program.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    data = subprocess.check_output(["git","archive",commit,"app","macos/native_host.py",
                                    "desktop.py","workbench_mcp.py","VERSION","requirements-py312.lock"])
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        expected = {f.name.removeprefix("macos/"):sha256(archive.extractfile(f).read()).hexdigest()
                    for f in archive if f.isfile()}
    additional = {k:v for k,v in files.items() if k not in expected}
    assert set(additional) == (set() if stage=="n2" else {"app/first-catalog.json","app/first-catalog.sha256"})
    assert files == expected | additional
    if additional:
        assert additional["app/first-catalog.json"] == (program / "app/first-catalog.sha256").read_text()
    print(json.dumps(dict(stage=stage, application=commit, version=info["CFBundleShortVersionString"],
        build=info["CFBundleVersion"], identity=bundle, sources=len(expected), generated=additional,
        manifest=sha256(json.dumps(files,sort_keys=True).encode()).hexdigest())))
