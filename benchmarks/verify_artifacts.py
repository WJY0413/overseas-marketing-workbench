"""Offline RC2/RC3 verification. Never unpack to disk, import Workbench or open a profile."""

import argparse
import hashlib
import json
import tarfile
import zipfile
from pathlib import Path

REF = json.loads(
    (Path(__file__).parent / "results/checkpoint/identity.json").read_text()
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source(path):
    key = digest(path)
    assert key in (REF["git_archive"], REF["github_zip"]), "ZIP differs from snapshot"
    with zipfile.ZipFile(path) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        prefix = "" if key == REF["git_archive"] else names[0].split("/")[0] + "/"
        assert all(name.startswith(prefix) for name in names)
        files = {name.removeprefix(prefix): archive.read(name) for name in names}
        assert len(files) == len(names) == REF["equal_zip_entries"]
    manifest = files.pop("SHA256SUMS.txt")
    assert sha(manifest) == REF["manifest_sha256"]
    expected = {}
    for line in manifest.decode().splitlines():
        value, name = line.split("  ", 1)
        expected[name] = value
    assert {k: sha(v) for k, v in files.items()} == expected
    assert len(expected) == REF["verified_digests"]
    program = {
        k: v
        for k, v in expected.items()
        if k.startswith("app/")
        or k in ("desktop.py", "VERSION", "requirements-py312.lock", "workbench_mcp.py")
    }
    assert len(program) == REF["equal_source_install_image"]
    assert (
        sha("".join(f"{program[k]}  {k}\n" for k in sorted(program)).encode())
        == REF["program_manifest_sha256"]
    )
    for name in ("__init__.py", "plugin.yaml", "agent_client.py"):
        rel = "app/" if name == "agent_client.py" else "plugins/workbench/"
        assert (
            expected[rel + name]
            == REF["staged_file_sha256"]["staged/workbench/" + name]
        )
    print(f"ZIP {key} · {len(expected)} files verified")
    return program


def installed(path, program):
    names = {"program/" + k: v for k, v in program.items()}
    names.update(REF["staged_file_sha256"])
    for name, value in names.items():
        assert digest(path / name) == value, name
    print(f"Linux fixture · {len(names)} files verified")


def image(path, program):
    # Only this specific uncompressed docker image save, not a generic OCI parser.
    assert digest(path) == REF["docker_save_sha256"], "Docker tar differs from snapshot"
    with tarfile.open(path) as archive:
        (manifest,) = json.load(archive.extractfile("manifest.json"))
        data = archive.extractfile(manifest["Config"]).read()
        assert "sha256:" + sha(data) == REF["image_id"]
        config = json.loads(data)
        assert config["os"] + "/" + config["architecture"] == REF["platform"]
        assert config["rootfs"]["diff_ids"] == REF["image_layers"]
        seen = {}
        for name, value in zip(manifest["Layers"], REF["image_layers"], strict=True):
            with archive.extractfile(name) as layer:
                assert (
                    "sha256:" + hashlib.file_digest(layer, "sha256").hexdigest()
                    == value
                )
            with tarfile.open(fileobj=archive.extractfile(name), mode="r|") as members:
                for item in members:
                    key = item.name.removeprefix("./")
                    if not key.startswith("opt/workbench/"):
                        continue
                    key = key.removeprefix("opt/workbench/")
                    assert not Path(key).name.startswith(".wh.")
                    if key in program:
                        assert item.isfile()
                        seen[key] = sha(members.extractfile(item).read())
    assert seen == program
    print(f"Docker · {len(REF['image_layers'])} layers and {len(seen)} files verified")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--tar", type=Path)
    parser.add_argument("--fixture", type=Path)
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--plan", action="store_true", help="Use the RC3b identity")
    which.add_argument("--catalog", action="store_true", help="Use the RC3 identity")
    args = parser.parse_args()
    if args.catalog or args.plan:
        section = "plan" if args.plan else "catalog"
        REF = json.loads(
            (Path(__file__).parent / "results" / section / "identity.json").read_text()
        )
    selected = source(args.zip)
    if args.fixture:
        installed(args.fixture, selected)
    if args.tar:
        image(args.tar, selected)
