"""RC3c Docker evidence. The worker, trial, seed and timers are unchanged."""

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess as sp
import sys
import zipfile
import zlib
from base64 import b64encode
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory

import catalog_bench as bench
import verify_artifacts as verify

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
DATA = RESULTS / "live-docker"
IMAGES = {
    "b": "sha256:2b8574faa4cb6cc83d115b16afd8ae86dd2af6da3c00b077b43c03630763693b",
    "c": "sha256:dad07910e6d10b55a95b481ffefabf38db8b8a5fe9916faea648758f76551b8d",
}
OPTIONS = [
    "docker",
    "run",
    "--pull=never",
    "--rm",
    "-i",
    "--network",
    "none",
    "--read-only",
    "--tmpfs",
    "/tmp:mode=1777,size=128m",
    "--tmpfs",
    "/profile:uid=10001,gid=10001,mode=0700",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges:true",
    "--pids-limit",
    "64",
]
ORDERS = [s.replace("1", "").translate(str.maketrans("23", "bc")) for s in bench.ORDERS]


def identity(name):
    return json.loads((RESULTS / name / "identity.json").read_text())


def check_tar(args):
    ref = identity("live")
    assert verify.digest(args.zip) == ref["git_archive"]
    with zipfile.ZipFile(args.zip) as z:
        manifest = z.read("SHA256SUMS.txt")
        assert verify.sha(manifest) == ref["manifest_sha256"]
        files = {s[66:]: s[:64] for s in manifest.decode().splitlines()}
        assert len(files) == ref["verified_digests"]
        assert all(verify.sha(z.read(k)) == v for k, v in files.items())
    program = {
        k: v
        for k, v in files.items()
        if k.startswith("app/")
        or k in ("desktop.py", "workbench_mcp.py", "requirements-py312.lock", "VERSION")
    }
    digest = verify.sha(
        "".join(f"{program[k]}  {k}\n" for k in sorted(program)).encode()
    )
    assert (
        len(program) == ref["program_files"]
        and digest == ref["program_manifest_sha256"]
    )
    if args.record:
        (image,) = json.loads(
            sp.check_output(["docker", "image", "inspect", IMAGES["c"]])
        )
        assert image["Id"] == IMAGES["c"] and image["Config"]["User"] == "10001:10001"
        ref.update(
            image_id=image["Id"],
            platform=image["Os"] + "/" + image["Architecture"],
            image_layers=image["RootFS"]["Layers"],
            logical_bytes=image["Size"],
            docker_save_bytes=args.tar.stat().st_size,
            docker_save_sha256=verify.digest(args.tar),
        )
    else:
        stored = identity("live-docker")
        assert ref.items() <= stored.items()
        ref = stored
    assert ref["image_id"] == IMAGES["c"] and ref["platform"] == "linux/amd64"
    assert ref["image_layers"][:7] == identity("plan")["image_layers"][:7]
    assert args.tar.stat().st_size == ref["docker_save_bytes"]
    verify.REF = ref
    verify.image(args.tar, program)
    if args.record:
        with (DATA / "identity.json").open("x") as out:
            print(json.dumps(ref, indent=2), file=out)
    print(ref["application"], ref["image_id"], ref["docker_save_sha256"])


def compare(args):
    from measure import SEED

    source = args.source.resolve()
    assert sp.check_output(
        ["git", "-C", source, "rev-parse", "HEAD"], text=True
    ).strip() == ("69f1fc868adcd5508f383a468d0c488594c70d53")
    assert not sp.check_output(["git", "-C", source, "status", "--porcelain"])
    with TemporaryDirectory() as work:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": work,
            "PYTHONPATH": str(source),
            "WORKBENCH_DATA_DIR": work,
            "DRY_RUN_EMAIL": "true",
        }
        sp.run([args.python, "-c", SEED], env=env, cwd=work, check=True)
        dbpath = Path(work, "workbench.db")
        with closing(sqlite3.connect(dbpath)) as db:
            assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        seed = dbpath.read_bytes()
    key = hashlib.sha256(seed).hexdigest()
    packet = b64encode(zlib.compress(seed)).decode() + "\n"
    if args.packet:
        with args.packet.open("x") as out:
            out.write(packet)
    worker = Path(bench.__file__).read_text()
    versions = {}
    with ExitStack() as stack:
        procs = {}
        for k, image in IMAGES.items():
            cmd = OPTIONS + [
                "-v",
                str(args.driver.resolve()) + ":/driver:ro",
                image,
                "python",
                "-c",
                worker,
                "worker",
                "/opt/workbench",
                "python",
                "/driver",
            ]
            proc = sp.Popen(cmd, text=True, stdin=sp.PIPE, stdout=sp.PIPE)
            stack.callback(proc.wait, 45)
            stack.callback(proc.stdin.close)
            proc.stdin.write(packet)
            proc.stdin.flush()
            check, version = proc.stdout.readline().split()
            assert check == key
            procs[k] = proc
            versions[k] = {"id": image, "python": version}
        print(
            json.dumps(
                {
                    "platform": "docker",
                    "fixture": key,
                    "versions": versions,
                    "order": ORDERS,
                    "worker_sha256": verify.sha(worker.encode()),
                    "meter_sha256": verify.digest(args.driver / "measure.py"),
                }
            ),
            flush=True,
        )
        for i, order in enumerate(ORDERS):
            for k in order:
                proc = procs[k]
                proc.stdin.write(json.dumps(["sequence", i == 0, True]) + "\n")
                proc.stdin.flush()
                row = json.loads(proc.stdout.readline())
                print(
                    json.dumps(
                        dict(platform="docker", mode="sequence", trial=i, rc=k, **row),
                        separators=(",", ":"),
                    ),
                    flush=True,
                )
                print(
                    i,
                    k,
                    "crm",
                    row["pages"][bench.PAGES[3]]["ms"],
                    "queue",
                    row["force_ms"],
                    file=sys.stderr,
                    flush=True,
                )
    assert all(p.returncode == 0 for p in procs.values())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    cmd = sub.add_parser("verify")
    cmd.set_defaults(run=check_tar)
    cmd.add_argument("zip", type=Path)
    cmd.add_argument("tar", type=Path)
    cmd.add_argument("--record", action="store_true")
    cmd = sub.add_parser("compare")
    cmd.set_defaults(run=compare)
    for name in ("source", "python", "driver"):
        cmd.add_argument("--" + name, type=Path, required=True)
    cmd.add_argument("--packet", type=Path)
    args = parser.parse_args()
    args.run(args)
