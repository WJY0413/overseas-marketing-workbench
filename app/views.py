"""Compile the fixed UI at build time. Never store executable templates in a profile."""

from pathlib import Path

from jinja2 import FileSystemBytecodeCache
from starlette.templating import Jinja2Templates

_ROOT = Path(__file__).resolve().parent
_CACHE = _ROOT / "__pycache__" / "views"


class _Installed(FileSystemBytecodeCache):
    def dump_bytecode(self, bucket):
        # Source checkout, changed HTML, or a different Python: render normally.
        # Workers must not write to the program directory at runtime.
        pass


def ui():
    templates = Jinja2Templates(directory=_ROOT / "templates")
    if _CACHE.is_dir():
        templates.env.bytecode_cache = _Installed(str(_CACHE))
    return templates


if __name__ == "__main__":
    _CACHE.mkdir(parents=True, exist_ok=True)
    env = ui().env
    env.bytecode_cache = FileSystemBytecodeCache(str(_CACHE))
    for name in env.list_templates(extensions=["html"]):
        env.get_template(name)
