"""B-only evidence validation and immutable source/build/contract binding."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from benchmark_harness.core import digest, lock as file_lock, now, read_json, require, sha256, write_json
from benchmark_harness.macos import app_identity
from contracts import check_ax, check_data, local_file, same_json, text
from data_validation import RESULTS, check_reads

CONTRACTS = ("contracts/ax-contract.json", "data-interfaces.json", "public-contract.md", "testability/inventory.json")
METRICS = {"F1", "F2", "D1", "D3", "D4", "S1", "U1", "U2"}
KINDS = {"ax_actions", "data_read", "save_reopen", "regression", "ui_feedback"}
EXCLUDED = {".git", "node_modules", ".venv", "__pycache__", ".build", "build", "dist", ".ax-skill", "benchmark_gold"}


def project_root(project):
    path = Path(project).expanduser().resolve()
    require(path.is_dir(), "项目目录不存在")
    return path


def config(project):
    doc = read_json(project_root(project) / ".ax-skill/project.json")
    require(doc.get("schema_version") == 1 and doc.get("mode") == "existing-b", "非现成 B 改造项目")
    return doc


def source_digest(source, inputs):
    source = Path(source).resolve()
    require(source.is_dir() and isinstance(inputs, list) and inputs, "须登记源码目录与全部构建输入")
    records = {}

    def scan(path, label, ancestors):
        resolved = path.resolve()
        require(resolved.is_relative_to(source), f"源码符号链接越界：{label}")
        if path.is_symlink():
            records[f"link:{label}"] = str(path.readlink())
        if resolved.is_dir():
            require(resolved not in ancestors, f"源码符号链接循环：{label}")
            records[f"directory:{label}"] = ""
            for child in sorted(resolved.iterdir()):
                if child.name not in EXCLUDED and child.name != ".DS_Store":
                    scan(child, f"{label}/{child.name}", {*ancestors, resolved})
        else:
            require(resolved.is_file(), f"源码输入不存在：{label}")
            records[f"file:{label}"] = sha256(resolved)

    for item in inputs:
        require(text(item) and not Path(item).is_absolute() and ".." not in Path(item).parts, "source-path 须为源码内相对路径")
        scan(source / item, item, set())
    return digest(records)


def fingerprints(project):
    root = project_root(project)
    cfg = config(root)
    identity = app_identity(cfg["reference"])
    return {"reference_b": {k: identity[k] for k in ("app_sha256", "bundle_id", "executable_sha256")},
            "source_sha256": source_digest(cfg["source"], cfg["source_paths"]),
            "contracts_sha256": {rel: sha256(local_file(root, rel)) for rel in CONTRACTS}}


def inventory(document):
    require(document.get("schema_version") == 1, "inventory schema_version 无效")
    capabilities = document.get("capabilities")
    require(isinstance(capabilities, list) and capabilities, "须列出真实 capabilities")
    seen, included = set(), {}
    for cap in capabilities:
        cid = cap.get("id")
        require(text(cid) and cid not in seen and text(cap.get("description")), "能力 ID 缺失、重复或无说明")
        seen.add(cid)
        require(cap.get("status") in {"verified", "unverified", "unsupported", "defect"}, f"{cid} status 无效")
        require(type(cap.get("included")) is bool and type(cap.get("persistent")) is bool, f"{cid} 须明确 included/persistent")
        require(cap.get("interaction") in {"ui", "api", "transfer"}, f"{cid} interaction 无效")
        metrics = cap.get("metrics")
        require(isinstance(metrics, list) and all(m in METRICS for m in metrics), f"{cid} metrics 无效")
        require(cap.get("kind", "feature") in ("feature", "workflow"), f"{cid} kind 无效")
        if cap["included"]:
            require(cap["status"] == "verified" and metrics, f"{cid} 纳入项须真实验证并声明指标")
            included[cid] = cap
        else:
            require(text(cap.get("reason")), f"{cid} 排除项须有 reason")
    require(included, "没有已验证纳入项")
    return included


def gold_scope(included):
    features, workflows = [], []
    for cid, cap in sorted(included.items()):
        # Historical inventories used metric tags for both roles on one capability.
        kind = cap.get("kind")
        if kind == "workflow" or (kind is None and "F2" in cap["metrics"]):
            workflows.append(cid)
        if kind == "feature" or (kind is None and set(cap["metrics"]) != {"F2"}):
            features.append(cid)
    return {"feature_ids": features, "workflow_ids": workflows}


def check(project, *, run_data=False):
    root = project_root(project)
    if run_data:
        require((root / RESULTS).resolve().is_relative_to(root), "数据结果路径越界")
        (root / RESULTS).unlink(missing_ok=True)
    fp = fingerprints(root)
    scope = read_json(root / "testability/inventory.json")
    included = inventory(scope)
    ax = check_ax(read_json(root / "contracts/ax-contract.json"), root)
    contract = read_json(root / "data-interfaces.json")
    data = check_data(contract)
    reads = []
    if data["not_applicable"]:
        require(not any(c["persistent"] or {"D1", "D3"} & set(c["metrics"]) for c in scope["capabilities"]),
                "存在持久化能力或 D1/D3 时不能豁免数据接口")
    report = read_json(local_file(root, "testability/verification.json"))
    require(report.get("schema_version") == 1, "verification schema_version 无效")
    require(same_json(report.get("fingerprints"), fp), "验证记录与当前 B/源码/契约不一致，请重新执行真实验证")
    checks = report.get("checks")
    require(isinstance(checks, list) and checks, "须提供真实验证 checks")
    covered = {cid: set() for cid in included}
    targets, checked_targets, evidence, seen = set(ax["action_targets"] + data["read_targets"]), set(), {}, set()
    for item in checks:
        cid = item.get("id")
        require(text(cid) and cid not in seen and item.get("kind") in KINDS, "验证 check.id/kind 无效或重复")
        seen.add(cid)
        if item["kind"] == "data_read":
            require(not data["not_applicable"] and item.get("targets"), f"{cid} 须指定公开查询目标")
            reads.append(item)
        else:
            require(item.get("status") == "passed" and text(item.get("command")), f"{cid} 缺少通过状态或真实执行说明")
            require("actual" in item and "expected" in item and same_json(item["actual"], item["expected"]),
                    f"{cid} 实测结果与预期不一致")
        caps = item.get("capabilities")
        require(isinstance(caps, list) and caps and set(caps) <= set(included), f"{cid} 引用了无效能力")
        for cap in caps:
            if item["kind"] != "data_read" or "entity" in item:
                covered[cap].add(item["kind"])
        item_targets = item.get("targets", [])
        require(isinstance(item_targets, list) and all(t in targets for t in item_targets), f"{cid} targets 不在公开契约中")
        for target in item_targets:
            kind = "ax_actions" if target.startswith("ax:") else "data_read"
            require(item["kind"] == kind, f"{cid} target 与验证种类不符")
            checked_targets.add(target)
        files = item.get("evidence")
        require(isinstance(files, list) and files, f"{cid} 缺少实际执行证据")
        for record in files:
            require(isinstance(record, dict), "evidence 项须包含 path/sha256")
            path = local_file(root, record.get("path"))
            actual_hash = sha256(path)
            require(record.get("sha256") == actual_hash, f"{cid} 证据已变更：{record.get('path')}")
            evidence[record["path"]] = actual_hash
    require(targets <= checked_targets, f"契约目标尚未真实验证：{sorted(targets - checked_targets)}")
    for cid, cap in included.items():
        required = {"regression"}
        if cap["interaction"] == "ui":
            required.add("ax_actions")
        if cap["persistent"]:
            required.add("save_reopen")
        if cap["persistent"] or {"D1", "D3"} & set(cap["metrics"]):
            required.add("data_read")
        if "U1" in cap["metrics"]:
            required.add("ui_feedback")
        require(required <= covered[cid], f"{cid} 缺少验证：{sorted(required - covered[cid])}")
    if reads:
        result = check_reads(root, config(root)["reference"], contract, report, reads, execute=run_data)
        data["entities"] = result["entities"]
        evidence.update(result["evidence"])
    for rel in ax["evidence"]:
        evidence[rel] = sha256(local_file(root, rel))
    evidence["testability/verification.json"] = sha256(root / "testability/verification.json")
    binding = {"schema_version": 1, "mode": "existing-b", "fingerprints": fp, "evidence_sha256": evidence}
    binding["scope"] = gold_scope(included)
    return {"passed": True, "binding": binding, "capabilities": sorted(included),
            "metrics": sorted({m for c in included.values() for m in c["metrics"]}), "ax": ax, "data": data}


def binding(project):
    root = project_root(project)
    saved = read_json(root / ".ax-skill/reference-lock.json")
    current = check(root)["binding"]
    recorded = saved.get("binding")
    if isinstance(recorded, dict) and "scope" not in recorded:
        # The locked inventory digest already covers all inputs to gold_scope.
        recorded = {**recorded, "scope": current["scope"]}
    require(same_json(recorded, current), "B 锁版已失效：重新验证、lock，并 reset-reference 后重跑 Gold")
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="登记现成 B，不修改源码、不生成假证据")
    init.add_argument("project", type=Path)
    init.add_argument("--source", required=True, type=Path)
    init.add_argument("--source-path", action="append", required=True, help="相对源码目录的全部业务与构建输入，可重复")
    init.add_argument("--reference", required=True, type=Path)
    for command in ("inspect", "run-data-checks", "check", "lock", "status"):
        sub.add_parser(command).add_argument("project", type=Path)
    args = parser.parse_args()
    try:
        root = args.project.expanduser().resolve()
        if args.command == "init":
            root.mkdir(parents=True, exist_ok=True)
            require(not (root / ".ax-skill/project.json").exists(), "项目已初始化，请保留现有配置")
            require(not (root / "replica/app.json").exists(), "请使用独立工作目录，避免误接入旧复刻项目门槛")
            source = args.source.expanduser().resolve()
            source_digest(source, args.source_path)
            app_identity(args.reference)
            write_json(root / ".ax-skill/project.json", {"schema_version": 1, "mode": "existing-b",
                       "source": str(source), "source_paths": args.source_path,
                       "reference": str(args.reference.expanduser().resolve())})
            result = {"initialized": str(root), "next": "调查并写入公开契约、能力清单及真实验证证据"}
        elif args.command == "inspect":
            result = fingerprints(root)
        elif args.command == "status":
            result = {"project": config(root), "lock_exists": (root / ".ax-skill/reference-lock.json").is_file()}
            if result["lock_exists"]:
                try:
                    binding(root)
                    result["lock_valid"] = True
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    result.update(lock_valid=False, reason=str(exc))
        else:
            with file_lock(root / ".ax-skill/authoring.lock"):
                result = check(root, run_data=args.command == "run-data-checks")
                if args.command == "lock":
                    write_json(root / ".ax-skill/reference-lock.json", {"locked_at": now(), "binding": result["binding"]})
                    result["locked"] = True
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
