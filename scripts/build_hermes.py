"""Stage the self-contained plugin outside Hermes. No install, activation or credentials."""

import shutil
import sys
from pathlib import Path


def build(target):
    root = Path(__file__).resolve().parents[1]
    target.mkdir(parents=True, exist_ok=False)
    for source in ("plugins/workbench/__init__.py", "plugins/workbench/plugin.yaml", "app/agent_client.py"):
        shutil.copyfile(root / source, target / Path(source).name)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
