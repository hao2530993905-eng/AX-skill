"""Upstream evaluation CLI with locked B replay for AX projects."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

scripts_dir = str(Path(__file__).resolve().parent)
sys.path.insert(0, scripts_dir)
os.environ["PYTHONPATH"] = os.pathsep.join([scripts_dir, *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))])

from benchmark_harness.cli import main as upstream_main  # noqa: E402
from benchmark_harness.core import lock  # noqa: E402
from benchmark_harness.metric_gold import ALL_CATALOG_METRICS, MetricGold  # noqa: E402
from benchmark_gold import assert_gold_binding, context  # noqa: E402
import readiness  # noqa: E402


def main():
    argv = sys.argv[1:]
    # Preserve the original AX shorthand alongside upstream gold-check GOLD_DIR.
    project_check = (len(argv) == 2 and argv[0] == "gold-check"
                     and (Path(argv[1]).expanduser() / ".ax-skill").is_dir())
    if argv[:1] != ["replay"] and not project_check:
        if argv in ([], ["-h"], ["--help"]):
            print("AX 项目另支持 replay PROJECT（锁定 B 回放）与 gold-check PROJECT", flush=True)
        return upstream_main(argv)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("gold-check", help="校验当前 B 的测试包").add_argument("project", type=Path)
    replay = sub.add_parser("replay", help="在项目锁定的 B 上回放测试")
    replay.add_argument("project", type=Path)
    replay.add_argument("--metric", action="append", choices=ALL_CATALOG_METRICS)
    replay.add_argument("--case", action="append")
    replay.add_argument("--output", type=Path)
    replay.add_argument("--cache", type=Path)
    args = parser.parse_args()
    try:
        project = readiness.project_root(args.project)
        with lock(project / ".ax-skill/authoring.lock"):
            bound, identity = context(project)
            gold = MetricGold(project / "benchmark_gold")
            assert_gold_binding(gold, bound, identity)
            if args.command == "gold-check":
                return upstream_main(["gold-check", "--project", str(project), "--inspect-draft"])
            metrics = args.metric or list(gold.catalogs)
            gold.require_formal(metrics, allow_validated=True)
            # Reuse the original executor; the target is always resolved from locked B.
            command = ["test", "--project", str(project), "--candidate", identity["path"], "--allow-validated"]
            for metric in metrics:
                command.extend(["--metric", metric])
            for case in args.case or []:
                command.extend(["--case", case])
            for option in ("output", "cache"):
                if getattr(args, option) is not None:
                    command.extend([f"--{option}", str(getattr(args, option))])
            result = upstream_main(command)
            readiness.binding(project)
            return result
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
