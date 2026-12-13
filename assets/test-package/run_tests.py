"""Run the packaged Gold through the standard harness test command."""
import os
import sys
from pathlib import Path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    os.execv(sys.executable, [
        sys.executable, str(root / "scripts/harness.py"), "test",
        "--gold", str(root / "benchmark_gold"), "--output", str(root / "results"),
        *sys.argv[1:],
    ])
