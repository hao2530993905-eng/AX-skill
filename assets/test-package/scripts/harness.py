import os
import sys
from pathlib import Path


def _prepend_path(entries, target):
    filtered = [item for item in entries if item and item != target]
    return [target, *filtered]


def _bootstrap_paths():
    scripts_dir = str(Path(__file__).resolve().parent)
    sys.path[:] = _prepend_path(sys.path, scripts_dir)
    existing = os.environ.get("PYTHONPATH", "")
    parts = existing.split(os.pathsep) if existing else []
    os.environ["PYTHONPATH"] = os.pathsep.join(_prepend_path(parts, scripts_dir))
    if sys.dont_write_bytecode:
        os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


_bootstrap_paths()

from benchmark_harness.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
