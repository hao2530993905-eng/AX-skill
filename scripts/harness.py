"""Run imported self-contained harness, requiring an explicit app for evaluation."""
import os
import sys
from pathlib import Path

scripts_dir = str(Path(__file__).resolve().parent)
sys.path.insert(0, scripts_dir)
os.environ["PYTHONPATH"] = os.pathsep.join([scripts_dir, *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))])

from benchmark_harness.cli import main  # noqa: E402


if __name__ == "__main__":
    arguments = sys.argv[1:]
    evaluating = arguments[:1] == ["test"] or arguments[:2] == ["blackbox", "run"]
    boundary = arguments.index("--") if "--" in arguments else len(arguments)
    options = arguments[:boundary]
    explicit = any(a == "--candidate" or a.startswith("--candidate=") for a in options)
    if evaluating and not explicit and not any(a in options for a in ("--help", "-h")):
        import json
        print(json.dumps({"error": "评测须显式传 --candidate APP，避免误将 reference_b 当作 C"}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main())
