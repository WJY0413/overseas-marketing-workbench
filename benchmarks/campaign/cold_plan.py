"""Compare staged private native hosts on the same synthetic campaign snapshot; no GUI."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import urlencode

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.test_native610 import Payload, login, request


class Measured(Payload):
    def launch(self, *args):
        child = super().launch(*args)
        self.proc = psutil.Process(child.pid)
        return child

    def snap(self):
        m = self.proc.memory_info() if sys.platform == "darwin" else self.proc.memory_full_info()
        c = self.proc.cpu_times()
        return dict(rss=m.rss, pss=getattr(m, "pss", None), cpu_s=c.user + c.system)


def sample(bundle, seed):
    p = Measured(bundle)
    result = {"build": p.info["CFBundleVersion"]}
    with TemporaryDirectory(dir="/tmp") as tmp:
        root = Path(tmp)
        (root/".native-profile").write_text("Workbench Native 6.1.0\n")
        (root/"data").mkdir(mode=0o700)
        with closing(sqlite3.connect(seed.as_uri() + "?mode=ro", uri=True)) as src:
            assert src.execute("SELECT count(*) FROM sender_accounts WHERE smtp_host='mock.invalid'").fetchone() == (4,)
            assert src.execute("SELECT count(*) FROM email_drafts").fetchone() == (14363,)
            assert not src.execute("SELECT 1 FROM email_drafts WHERE status IN ('queued','sending','approved','send_unknown')").fetchone()
            with closing(sqlite3.connect(root/"data/workbench.db")) as db:
                src.backup(db)
        with p.session(root) as hello:
            cookie = login(hello)
            headers = dict(cookie, Origin="http://127.0.0.1:" + str(hello["port"]))
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            form = urlencode(dict(customer_library="dealer", limit=5000)).encode()
            assert not json.loads(request(hello, "/health", cookie)[2])["core"]
            result["start"] = p.snap()
            for stage in ("cold", "second", "activated"):
                if stage == "activated":
                    # /rules is now an ordinary read on unconfigured profiles.
                    result["activation_route"] = "/api/sync/bd-database/status"
                    t = monotonic()
                    assert request(hello, result["activation_route"], cookie)[0] == 200
                    result["activate_ms"] = (monotonic() - t) * 1000
                t = monotonic()
                status, _, raw = request(hello, "/api/planner/run", headers, body=form)
                ms = (monotonic() - t) * 1000
                assert status == 200
                assert json.loads(request(hello, "/health", cookie)[2])["core"] == (stage == "activated")
                plan = json.loads(raw)
                plan.pop("generated_at", None)
                assert len(plan["planned"]) == 1000
                digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
                assert result.setdefault("plan_sha256", digest) == digest
                result[stage] = dict(p.snap(), ms=round(ms, 3))
        assert not p.proc.is_running()
    return result


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 4:
        raise SystemExit("cold_plan.py A/payload B/payload synthetic_seed.db")
    os.umask(0o077)
    a, b, seed = map(Path, sys.argv[1:])
    digest = None
    for bundle in (a, b, b, a) * 2:
        data = sample(bundle.resolve(), seed.resolve())
        print(json.dumps(data), flush=True)
        digest = digest or data["plan_sha256"]
        assert data["plan_sha256"] == digest
