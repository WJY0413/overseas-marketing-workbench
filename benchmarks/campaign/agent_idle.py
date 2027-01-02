"""Private, empty-profile on-demand service check. No AppKit, IMAP or SMTP."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.test_native610 import Payload, login, request


def measure(proc):
    mem = proc.memory_info() if sys.platform == "darwin" else proc.memory_full_info()
    cpu = proc.cpu_times()
    return dict(rss=mem.rss, pss=getattr(mem, "pss", None), cpu_s=cpu.user + cpu.system)


def run(payload, root):
    # Import just the packaged client into the test driver. Its host is a direct
    # child here, so the driver can verify its exit without enumerating the Mac.
    import os
    import importlib.util
    from unittest.mock import patch
    p = Payload(payload)
    tool = "workbench_status"
    names = p.mcp(root, "tools/list")["result"]["tools"]
    assert not root.exists() and all(i["annotations"]["readOnlyHint"] for i in names)
    spec = importlib.util.spec_from_file_location("isolated_plugin", p.resources/"integrations/workbench/__init__.py")
    plugin = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = plugin
    spec.loader.exec_module(plugin)

    class Registry:
        def __init__(self):
            self.tools = {}

        def register_tool(self, **entry):
            self.tools[entry["name"]] = entry["handler"]

    host = Registry()
    parent = psutil.Process()
    with patch.dict(os.environ, WORKBENCH_NATIVE_PROFILE=str(root), WORKBENCH_AGENT_WRITE="true"):
        plugin.register(host)
        assert set(host.tools) == {i["name"] for i in names}
        assert not root.exists()
        t = monotonic()
        result = json.loads(host.tools[tool]({}))
        cold = monotonic() - t
        assert result["dry_run"] and not result["senders"] and not result["inboxes"]
        children = [c for c in parent.children() if "--agent-host" in c.cmdline()]
        assert len(children) == 1
        proc = children[0]
        first = measure(proc)
        if sys.platform.startswith("linux"):
            assert not proc.net_connections(kind="inet")
        times = []
        for _ in range(20):
            t = monotonic()
            assert json.loads(host.tools[tool]({})) == result
            times.append(round(1000 * (monotonic() - t), 3))
        mcp = p.mcp(root, "tools/call", name=tool)["result"]
        assert json.loads(mcp["content"][0]["text"]) == result
        assert not (root/"data/workbench.db").exists()
        t = monotonic()
        active = measure(proc)
        sleep(3)
        quiet = measure(proc)
        while proc.is_running() and monotonic() - t < 10:
            sleep(.025)
        elapsed = monotonic() - t
        assert not proc.is_running() and not any(root.glob("*.sock"))
        # New owner after a full idle exit. Attach interactively via private
        # test pipes and prove that the endpoint is not replaced.
        assert json.loads(host.tools[tool]({})) == result
        inode = (root/"agent.sock").stat().st_ino
        with p.session(root) as hello:
            assert hello["welcome"]
            assert not json.loads(request(hello, "/health", login(hello))[2])["core"]
            assert (root/"agent.sock").stat().st_ino == inode
        assert not any(root.glob("*.sock"))
    return dict(build=p.info["CFBundleVersion"], readonly=len(names), cold_ms=1000*cold,
                warm_ms=times, first=first, active=active, quiet_3s=quiet,
                exited_s=elapsed, linux_no_inet=True if sys.platform.startswith("linux") else None,
                mcp_and_hermes_same_result=True, attached_same_owner=True)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("agent_idle.py isolated-test-bundle")
    with TemporaryDirectory(dir="/tmp") as tmp:
        print(json.dumps(run(Path(sys.argv[1]).resolve(), Path(tmp)/"synthetic"), indent=2))
