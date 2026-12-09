"""Produce Gold from a locked existing B, without original-A or replica-project gates."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import readiness
from benchmark_harness import metric_gold, metric_runner
from benchmark_harness.core import lock, read_json, require
from benchmark_harness.macos import app_identity


def context(project):
    bound = readiness.binding(project)
    cfg = readiness.config(project)
    identity = app_identity(cfg["reference"])
    require(identity["app_sha256"] == bound["fingerprints"]["reference_b"]["app_sha256"], "B 在检查期间发生变化")
    return bound, identity


def assert_gold_binding(gold, bound, identity):
    require(gold.manifest.get("project_binding") == bound, "Gold 与当前 B 锁版不一致，请 reset-reference 并重新验证")
    recorded = gold.manifest.get("reference_b") or {}
    require(recorded.get("app_sha256") == identity["app_sha256"] and recorded.get("bundle_id") == identity["bundle_id"],
            "Gold 的 B 构建不一致，请 reset-reference 并重新验证")


def execute(args):
    project = readiness.project_root(args.project)
    gold_path = project / "benchmark_gold"
    exists = (gold_path / "manifest.json").is_file()
    if args.command == "plan":
        return {"mode": "existing-b", "project": readiness.config(project),
                "gold": metric_gold.MetricGold(gold_path).summary() if exists else None,
                "default_minimums": metric_gold.DEFAULT_MINIMUMS,
                "requirement": "真实能力与可验证业务断言优先；自定义数量须说明理由；正式写入要求有效 B 锁版"}
    bound, identity = context(project)
    gold = metric_gold.MetricGold(gold_path) if exists else None
    if gold is not None and args.command != "reset-reference":
        assert_gold_binding(gold, bound, identity)
    kwargs = {"reference_b": identity, "project_binding": bound, "brand_tokens": [Path(identity["path"]).stem]}
    if args.command == "generate":
        return metric_gold.generate(project, args.metric, read_json(args.document), **kwargs)
    require(gold is not None, "请先 generate 至少一个业务指标")
    if args.command == "validate":
        result = metric_runner.validate(project, args.metric, identity["path"], cache_dir=args.cache,
                                        project_binding=bound, brand_tokens=kwargs["brand_tokens"])
        # Execution must not silently change source, app, contracts or readiness evidence.
        readiness.binding(project)
        return result
    if args.command == "ui-checks":
        return metric_gold.update_ui_checks(project, read_json(args.document), metric_scope=args.metric,
                                             merge=not args.replace, **kwargs)
    if args.command == "freeze":
        return metric_gold.freeze(project, args.metric)
    if args.command == "export":
        return metric_gold.export(project, args.destination)
    if args.command == "reset-reference":
        return metric_gold.reset_reference(project, reason=args.reason, **kwargs)
    if args.command == "check":
        return {"passed": True, **gold.summary()}
    raise ValueError("未知命令")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("plan", "generate", "validate", "ui-checks", "freeze", "export", "reset-reference", "check"):
        child = sub.add_parser(command)
        child.add_argument("project", type=Path)
        if command in {"generate", "ui-checks"}:
            child.add_argument("document", type=Path)
        if command in {"generate", "validate"}:
            child.add_argument("--metric", choices=metric_gold.METRIC_NAMES, required=True)
        elif command in {"ui-checks", "freeze"}:
            child.add_argument("--metric", choices=metric_gold.METRIC_NAMES)
        if command == "ui-checks":
            child.add_argument("--replace", action="store_true", help="默认合并；替换仍受冻结保护")
        if command == "validate":
            child.add_argument("--cache", type=Path)
        if command == "export":
            child.add_argument("destination", type=Path)
        if command == "reset-reference":
            child.add_argument("--reason", required=True)
    args = parser.parse_args()
    try:
        root = readiness.project_root(args.project)
        # Same lock as readiness lock; engine retains its global GUI execution lock.
        with lock(root / ".ax-skill/authoring.lock"):
            result = execute(args)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 1 if result.get("status") == "failed" else 0
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
