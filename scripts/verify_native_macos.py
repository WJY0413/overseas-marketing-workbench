"""macOS-only post-build check. Does not launch a window or create a user profile."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import plistlib
import subprocess
import sys


def verify(bundle, isolated_check=False):
    if sys.platform != "darwin":
        raise SystemExit("Needs macOS and a compiled bundle")
    if not bundle.is_absolute() or bundle.suffix != ".app":
        raise SystemExit("Expected the new candidate's absolute .app path")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", bundle], check=True)
    contents = bundle / "Contents"
    binary = contents / "MacOS/Workbench"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    identity = "local.workbench.mail.native.rc" + (".n6203check" if isolated_check else "")
    if (info.get("CFBundleIdentifier") != identity
            or info.get("CFBundleVersion") != "620.3"
            or info.get("CFBundleShortVersionString") != "6.20"
            or info.get("CFBundleExecutable") != "Workbench"):
        raise SystemExit("Unexpected bundle identity")
    archs = subprocess.check_output(["/usr/bin/lipo", "-archs", binary], text=True).split()
    frameworks = subprocess.check_output(["/usr/bin/otool", "-L", binary], text=True)
    if platform.machine() not in archs or any(name not in frameworks for name in
                                             ("AppKit.framework", "WebKit.framework")):
        raise SystemExit("Expected native AppKit and WebKit executable")
    # Discovery only. The app must replace itself with the stdio process before NSApp starts.
    message = json.dumps(dict(jsonrpc="2.0", id=1, method="tools/list")) + "\n"
    result = subprocess.run([binary, "--mcp"], text=True, input=message, capture_output=True,
                            check=True, timeout=15)
    tools = json.loads(result.stdout)["result"]["tools"]
    if ("workbench_status" not in {t["name"] for t in tools}
            or not all(t["annotations"]["readOnlyHint"] for t in tools)):
        raise SystemExit("Unexpected native tool set")
    print(json.dumps(dict(archs=archs, macOS=platform.mac_ver()[0], bundle_id=identity, build=info["CFBundleVersion"],
                          binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                          embedded=info["WorkbenchInterpreter"] == "embedded",
                          readonly_discovery=len(tools), window_tested=False)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--isolated-check", action="store_true", help="Require the isolated 6.20 test identity")
    args = parser.parse_args()
    verify(args.bundle, args.isolated_check)
