"""Read-only to full activation on the exact frozen campaign snapshot; no UI or WAN."""
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p0_630.pages import one, ORDERS

ORDER = "ABBABAAB" * 5
SEED = "0e400e742c28837cbaace4277ecad6dff6c5e02cbe4fd859846460e9448f3d5e"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    os.umask(0o077)
    lab = Path(sys.argv[1]).resolve()
    seed = (lab/"A/seed/data/workbench.db").resolve()
    assert digest(seed) == SEED
    wal = seed.with_name(seed.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    bundles = {k: (lab/k/"payload").resolve() for k in "AB"}
    models = {k: digest(p/"Contents/Resources/program/app/models.py") for k,p in bundles.items()}
    assert models["A"] != models["B"]
    print(json.dumps(dict(order=ORDER, model_sha256=models, seed_sha256=SEED,
                          platform=platform.platform(), python=platform.python_version(),
                          cpu=Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                          mem=Path("/sys/fs/cgroup/memory.max").read_text().strip())), flush=True)
    for i, key in enumerate(ORDER):
        for order in ORDERS[::1 if i % 2 == 0 else -1]:
            print(json.dumps(dict(label=key, **one(bundles[key], seed, order))), flush=True)
