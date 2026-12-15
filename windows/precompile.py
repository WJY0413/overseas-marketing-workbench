"""Optional Windows build step. Run with matching CPython 3.14 before make_manifest.py."""
from pathlib import Path
import py_compile
import sys

# Limit the cache to framework code used on the first page. Never cache app or user files.
PACKAGES = ("sqlalchemy", "sqlmodel", "pydantic", "starlette", "fastapi", "jinja2", "anyio", "uvicorn")


def build(root: Path):
    if sys.version_info[:2] != (3, 14) or not (root / "runtime/python314.dll").is_file():
        raise SystemExit("Use CPython 3.14 with a staged Windows runtime")
    packages = root / "runtime/Lib/site-packages"
    for package in PACKAGES:
        for source in (packages / package).rglob("*.py"):
            parts = source.relative_to(packages).parts
            if "testing" in parts or "tests" in parts or ("dialects" in parts and "sqlite" not in parts):
                continue
            # The installer can change timestamps. CPython checks the source hash on import.
            py_compile.compile(str(source), dfile=source.relative_to(root).as_posix(),
                               invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
                               doraise=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
