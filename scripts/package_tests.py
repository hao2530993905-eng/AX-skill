"""Bundle the standalone harness and a manifest-only snapshot of v2 Gold."""
import argparse
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark_harness.core import lock
from benchmark_harness.metric_gold import MetricGold
from benchmark_harness.metric_runner import _snapshot_gold


def package(project, destination):
    skill = Path(__file__).resolve().parents[1]
    target = destination.expanduser().resolve()
    source = project.expanduser().resolve()
    if target.exists() or target.is_relative_to(source / "benchmark_gold") or target.is_relative_to(skill):
        raise ValueError("请指定 Skill 和 benchmark_gold 以外的新目录")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "TestPackage"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store")
        shutil.copytree(skill / "assets/test-package", stage, ignore=ignore)
        shutil.copytree(skill / "scripts/benchmark_harness", stage / "scripts/benchmark_harness", ignore=ignore)
        shutil.copy2(skill / "LICENSE", stage / "LICENSE")
        lock_path = ".ax-skill/authoring.lock" if (source / ".ax-skill/project.json").is_file() else "replica/gold-metrics.lock"
        with lock(source / lock_path):
            gold = MetricGold(source / "benchmark_gold")
            _snapshot_gold(gold, stage / "benchmark_gold")
        states = {m: gold.manifest["metrics"][m]["status"] for m in gold.catalogs}
        with (stage / "README.md").open("a", encoding="utf-8") as readme:
            readme.write("\n## 本包指标状态\n\n")
            for name, state in states.items():
                readme.write(f"- {name} `{state}`\n")
        stage.rename(target)
    return {"package": str(target), "metrics": states}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(package(args.project, args.destination), ensure_ascii=False))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
