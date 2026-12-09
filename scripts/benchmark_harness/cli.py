"""v2 CLI for benchmark-harness (metric-cases + reference_b + S1/U1/U2)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import __version__, macos
from .core import HarnessError, Run, read_json, require, verify_run
from .metric_gold import METRIC_NAMES, MetricGold
from .metric_runner import _select_cases, execute_run
from .report import report
from .testkit.gold_bridge import GoldContext


def parser():
    fmt = argparse.RawDescriptionHelpFormatter
    root = argparse.ArgumentParser(
        prog="harness",
        description="macOS v2 分指标独立 pytest 黑盒评测与 S1/U1/U2 自动界面评分",
        formatter_class=fmt,
        epilog=(
            "默认候选规则：\n"
            "  test 与 blackbox run 省略 --candidate 时默认评测 Ground Truth (reference_b)：\n"
            "  1) --project 下存在 <project>/replica/app.json 时读取 replica.app_path；\n"
            "  2) 否则回退到 <gold>/manifest.json[\"reference_b\"][\"path\"]；\n"
            "  3) 若均不存在则报错要求显式提供 --candidate APP（可用 --candidate A.app 校验原版 A）。\n"
            "输出格式：\n"
            "  所有子命令向 stdout 输出 JSON 结果；出错时向 stderr 输出 JSON {\"error\", \"type\"}。"
        ),
    )
    root.add_argument("--version", action="version", version=__version__)
    sub = root.add_subparsers(dest="command", required=True)

    check = sub.add_parser(
        "doctor",
        help="编译原生辅助程序并检查环境、权限及 blackbox / visual 依赖",
        formatter_class=fmt,
        epilog="输出格式：\n  向 stdout 输出 JSON 格式的平台、编译产物、系统环境与 blackbox / visual 依赖状态。",
    )
    check.add_argument("--cache", type=Path, default=Path(".harness/bin"), help="原生辅助程序缓存目录")

    checking = sub.add_parser(
        "gold-check",
        help="校验 v2 metric-cases Gold 包完整性与可选 ui_checks.json",
        formatter_class=fmt,
        epilog="输出格式：\n  向 stdout 输出 JSON 格式的 Gold 校验摘要（含 gold_id, status, metrics, ui_checks）。",
    )
    checking.add_argument("gold", nargs="?", type=Path, help="Gold 包目录路径（与 --gold 二选一）")
    checking.add_argument("--gold", dest="gold_flag", type=Path, help="Gold 包目录路径（--project 下默认为 <project>/benchmark_gold）")
    checking.add_argument("--project", type=Path, help="复刻项目目录；未指定 gold 时默认检查 <project>/benchmark_gold")
    checking.add_argument("--inspect-draft", action="store_true", help="只读检查草案结构；不赋予正式运行资格")

    test = sub.add_parser(
        "test",
        help="在隔离运行目录中执行 v2 分指标独立 pytest 并生成验证报告",
        formatter_class=fmt,
        epilog=(
            "输出格式：\n"
            "  向 stdout 输出 JSON 运行汇总（含 run, candidate_source, candidate_relation, "
            "results, metrics, business, ui_metrics, report）。"
        ),
    )
    test.add_argument("--project", type=Path, help="复刻项目目录；默认定位 <project>/benchmark_gold 及 replica/work/harness/ 下输出/缓存目录")
    test.add_argument("--gold", required=False, default=None, type=Path, help="Gold 包目录路径（--project 下默认为 <project>/benchmark_gold）")
    test.add_argument("--candidate", type=Path, default=None, help="候选 .app 路径；省略时按 replica/app.json[replica.app_path] -> manifest.reference_b.path 回退")
    test.add_argument("--metric", action="append", choices=METRIC_NAMES, help="只运行所选指标（可重复）")
    test.add_argument("--case", action="append", help="只运行所选独立用例 ID（可重复）")
    test.add_argument("--output", type=Path, default=None, help="新运行的父目录（--project 下默认为 <project>/replica/work/harness/runs，否则为 .harness/runs）")
    test.add_argument("--cache", type=Path, default=None, help="原生辅助程序缓存目录（通过 HARNESS_CACHE_DIR 传给测试）")
    test.add_argument("--tests", type=Path, default=None, help="可选候选操作脚本根目录（覆盖 Gold 内置 suites/）")
    test.add_argument("--inspect-draft", action="store_true", help="诊断草案 Gold，不计入正式通过")
    test.add_argument("--allow-validated", action="store_true", help="允许对已验证尚未冻结（validated）的指标执行预冻结评测")
    test.add_argument("pytest_args", nargs=argparse.REMAINDER, help="透传给 pytest 的额外参数（放在 -- 之后）")

    blackbox = sub.add_parser(
        "blackbox",
        help="Candidate C 黑盒 pytest 评测（plan / run）",
        formatter_class=fmt,
        epilog=(
            "子命令与参数：\n"
            "  plan  [--project PROJECT_DIR] [--gold GOLD_DIR] [--inspect-draft]\n"
            "  run   [--project PROJECT_DIR] [--gold GOLD_DIR] [--candidate APP] [--tests DIR]\n"
            "        [--metric M]... [--case ID]... [--output DIR] [--cache DIR]\n"
            "        [--results FILE] [--inspect-draft] [--allow-validated] [-- PYTEST_ARGS...]\n"
            "输出格式：\n"
            "  plan 与 run 均向 stdout 输出 JSON 结构化结果。"
        ),
    )
    bb_sub = blackbox.add_subparsers(dest="blackbox_action", required=True)
    bb_plan = bb_sub.add_parser(
        "plan",
        help="校验 Gold 并导出面向黑盒 pytest 的评测目标清单",
        formatter_class=fmt,
        epilog="输出格式：\n  向 stdout 输出 JSON 格式的黑盒评测目标清单（含 catalogs, ui_checks, u2_config）。",
    )
    bb_plan.add_argument("--project", type=Path, help="复刻项目目录；默认使用 <project>/benchmark_gold")
    bb_plan.add_argument("--gold", required=False, default=None, type=Path, help="Gold 包目录路径（--project 下默认为 <project>/benchmark_gold）")
    bb_plan.add_argument("--inspect-draft", action="store_true", help="只读检查草案结构；不赋予正式运行资格")

    bb_run = bb_sub.add_parser(
        "run",
        help="隔离运行 Candidate C 黑盒 pytest 用例并输出五态业务与 UI 评分汇总",
        formatter_class=fmt,
        epilog=(
            "输出格式：\n"
            "  向 stdout 输出 JSON 评测汇总（含 run, candidate_source, candidate_relation, "
            "results, metrics, business, ui_metrics, report, results_file）。"
        ),
    )
    bb_run.add_argument("--project", type=Path, help="复刻项目目录；默认使用 <project>/benchmark_gold 并输出到 <project>/replica/work/harness/blackbox-runs")
    bb_run.add_argument("--gold", required=False, default=None, type=Path, help="Gold 包目录路径（--project 下默认为 <project>/benchmark_gold）")
    bb_run.add_argument("--candidate", required=False, default=None, type=Path, help="候选 .app 路径；省略时回退到 reference_b")
    bb_run.add_argument("--tests", type=Path, default=None, help="可选候选操作脚本根目录（含 F1/tests 等）")
    bb_run.add_argument("--metric", action="append", choices=METRIC_NAMES, help="独立选择指标（可重复）")
    bb_run.add_argument("--case", action="append", help="独立选择用例 ID（可重复）")
    bb_run.add_argument("--output", type=Path, default=None, help="运行父目录（--project 下默认为 <project>/replica/work/harness/blackbox-runs，否则为 .harness/blackbox-runs）")
    bb_run.add_argument("--cache", type=Path, default=None, help="原生辅助程序缓存目录（通过 HARNESS_CACHE_DIR 传给测试）")
    bb_run.add_argument("--results", type=Path, default=None, help="将完整运行结果 JSON 同步写入指定路径")
    bb_run.add_argument("--inspect-draft", action="store_true", help="允许检查草案 Gold；不赋予正式运行资格")
    bb_run.add_argument("--allow-validated", action="store_true", help="允许对已验证尚未冻结（validated）的指标执行预冻结评测")
    bb_run.add_argument("pytest_args", nargs=argparse.REMAINDER, help="透传给 pytest 的额外参数（放在 -- 之后）")

    for name, help_text, epilog in (
        ("verify", "检查运行证据、哈希链、业务汇总及 UI 评分完整性", "输出格式：\n  向 stdout 输出 JSON 完整性校验结果（run_id, events, cases, integrity, errors）。"),
        ("report", "生成本地 HTML 时间线、业务卡片与 B/C UI 证据对照", "输出格式：\n  向 stdout 输出 JSON 报告摘要（含 html 路径、完整性结果、business 与 ui_metrics）。"),
        ("status", "查看运行状态", "输出格式：\n  向 stdout 输出 JSON 运行清单（run.json 内容）。"),
    ):
        item = sub.add_parser(name, help=help_text, formatter_class=fmt, epilog=epilog)
        item.add_argument("run", type=Path, help="已有运行目录路径")

    return root


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), flush=True)


def _concise_ui_metrics(ui_metrics):
    if not isinstance(ui_metrics, dict):
        return None
    metrics = ui_metrics.get("metrics") if isinstance(ui_metrics.get("metrics"), dict) else {}
    formula = ui_metrics.get("formula") if isinstance(ui_metrics.get("formula"), dict) else {}
    u2 = metrics.get("U2") if isinstance(metrics.get("U2"), dict) else {}
    return {
        "schema_version": ui_metrics.get("schema_version", 2),
        "formula_version": formula.get("u2_formula_version"),
        "lpips_status": u2.get("lpips_status", formula.get("lpips_status")),
        "degraded": bool(u2.get("degraded")),
        "degraded_reason": u2.get("degraded_reason", formula.get("degraded_reason")),
        "metrics": metrics,
        "checkpoint_count": len(ui_metrics.get("checkpoints") or []),
    }


def _concise_report(report_info):
    if not isinstance(report_info, dict):
        return report_info
    if "ui_metrics" in report_info:
        return {**report_info, "ui_metrics": _concise_ui_metrics(report_info.get("ui_metrics"))}
    return report_info


def _resolve_project_dir(project_arg):
    if project_arg is None:
        return None
    path = Path(project_arg).expanduser().resolve()
    require(path.is_dir(), f"项目目录不存在：{path}")
    return path


def _resolve_gold_path(explicit_gold, project_dir):
    if explicit_gold is not None:
        return explicit_gold
    if project_dir is not None:
        return project_dir / "benchmark_gold"
    raise HarnessError("须提供 --gold GOLD_DIR 或 --project PROJECT_DIR")


def _resolve_output_path(explicit_output, project_dir, *, blackbox=False):
    if explicit_output is not None:
        return explicit_output
    leaf = "blackbox-runs" if blackbox else "runs"
    if project_dir is not None:
        return project_dir / "replica/work/harness" / leaf
    return Path(".harness") / leaf


def _resolve_cache_path(explicit_cache, project_dir):
    if explicit_cache is not None:
        return explicit_cache
    if project_dir is not None:
        return project_dir / "replica/work/harness/bin"
    return Path(".harness/bin")


def _resolve_candidate(explicit_candidate, project_dir, gold):
    """Resolve candidate .app with deterministic reference_b fallback.

    1. Explicit `--candidate` -> `(resolved, "explicit_candidate")`.
    2. Else if `project_dir` given and `<project>/replica/app.json` exists: read `replica.app_path`
       (corrupt `app.json` or non-existent `app_path` -> error; omitted `replica.app_path` -> fall through).
    3. Else fallback to `gold.manifest["reference_b"]["path"]` -> `(resolved, "default_reference_b")`.
    4. Else raise `HarnessError` asking for `--candidate`.
    """
    if explicit_candidate is not None:
        resolved = Path(explicit_candidate).expanduser().resolve()
        return resolved, "explicit_candidate"

    if project_dir is not None:
        app_json_path = project_dir / "replica/app.json"
        if app_json_path.is_file():
            try:
                app_data = read_json(app_json_path)
            except (OSError, ValueError) as error:
                raise HarnessError(f"读取 replica/app.json 失败：{error}") from error
            require(isinstance(app_data, dict), f"replica/app.json 格式无效：{app_json_path}")
            replica = app_data.get("replica")
            if isinstance(replica, dict) and replica.get("app_path") is not None:
                raw_path = replica["app_path"]
                require(
                    isinstance(raw_path, str) and bool(raw_path.strip()),
                    f"replica/app.json 中 replica.app_path 无效：{app_json_path}",
                )
                candidate = Path(raw_path).expanduser()
                candidate = candidate.resolve() if candidate.is_absolute() else (project_dir / candidate).resolve()
                require(candidate.exists(), f"replica/app.json 指向的 reference_b 不存在：{candidate}")
                return candidate, "default_reference_b"

    ref_b = gold.manifest.get("reference_b") if isinstance(gold.manifest, dict) else None
    if isinstance(ref_b, dict) and isinstance(ref_b.get("path"), str) and ref_b["path"].strip():
        candidate = Path(ref_b["path"]).expanduser()
        candidate = candidate.resolve() if candidate.is_absolute() else (gold.path / candidate).resolve()
        require(candidate.exists(), f"Gold manifest.json 中 reference_b.path 指向的应用不存在：{candidate}")
        return candidate, "default_reference_b"

    raise HarnessError(
        "无法解析默认候选应用（未提供 --candidate，且未找到 replica/app.json[replica.app_path] "
        "或 Gold manifest.json[reference_b.path]）；请显式提供 --candidate APP"
    )


def _clean_pytest_args(raw_args):
    extra = list(raw_args or [])
    if extra and extra[0] == "--":
        extra = extra[1:]
    return extra


def _run_execution(args, *, mode: str):
    project_dir = _resolve_project_dir(args.project)
    gold_path = _resolve_gold_path(args.gold, project_dir)
    output_root = _resolve_output_path(args.output, project_dir, blackbox=(mode == "blackbox"))
    cache_dir = _resolve_cache_path(args.cache, project_dir)
    gold = MetricGold(gold_path)
    if args.metric is None and not args.case:
        if not args.inspect_draft:
            gold.require_formal(None, allow_validated=args.allow_validated)
    else:
        selected_metrics, _ = _select_cases(gold, metrics=args.metric, case_ids=args.case)
        if not args.inspect_draft:
            gold.require_formal(selected_metrics, allow_validated=args.allow_validated)
    candidate_path, candidate_source = _resolve_candidate(args.candidate, project_dir, gold)
    extra = _clean_pytest_args(getattr(args, "pytest_args", None))
    results_file = getattr(args, "results", None)

    run, harness_run, report_info = execute_run(
        gold,
        candidate_path,
        output_root,
        mode=mode,
        candidate_source=candidate_source,
        metrics=args.metric,
        case_ids=args.case,
        tests_root=args.tests,
        pytest_args=extra,
        cache_dir=cache_dir,
        inspect_draft=args.inspect_draft,
        allow_validated=args.allow_validated,
        results_file=results_file,
    )
    payload = {
        "run": str(run.path),
        "run_id": run.manifest["run_id"],
        "mode": mode,
        "candidate": harness_run["candidate"],
        "candidate_source": candidate_source,
        "candidate_relation": harness_run["candidate_relation"],
        "gold": harness_run["gold"],
        "selected_metrics": harness_run["selected_metrics"],
        "selected_cases": harness_run["selected_cases"],
        "results": harness_run["results"],
        "metrics": harness_run["metrics"],
        "business": harness_run["business"],
        "ui_metrics": _concise_ui_metrics(harness_run.get("ui_metrics")),
        "report": _concise_report(report_info),
    }
    if mode == "blackbox":
        payload["results_file"] = (
            str(Path(results_file).expanduser().resolve())
            if results_file is not None
            else str(run.path / "harness_run.json")
        )
    emit(payload)
    ok = harness_run["business"]["status"] == "passed"
    return 0 if ok else 1


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "doctor":
            emit(macos.doctor(args.cache))
        elif args.command == "gold-check":
            require(
                not (args.gold is not None and args.gold_flag is not None),
                "gold 位置参数与 --gold 仅能二选一，不能同时指定",
            )
            project_dir = _resolve_project_dir(args.project)
            gold_path = _resolve_gold_path(args.gold if args.gold is not None else args.gold_flag, project_dir)
            emit(MetricGold(gold_path, formal=not args.inspect_draft).summary())
        elif args.command == "test":
            return _run_execution(args, mode="test")
        elif args.command == "blackbox":
            if args.blackbox_action == "plan":
                project_dir = _resolve_project_dir(args.project)
                gold_path = _resolve_gold_path(args.gold, project_dir)
                emit(GoldContext(gold_path, formal=not args.inspect_draft).list_targets())
                return 0
            return _run_execution(args, mode="blackbox")
        else:
            run = Run(args.run)
            if args.command == "status":
                emit(run.manifest)
            elif args.command == "verify":
                result = verify_run(run)
                emit(result)
                return 0 if result["integrity"] == "ok" else 1
            elif args.command == "report":
                emit(_concise_report(report(run)))
        return 0
    except (HarnessError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(json.dumps({"error": str(error), "type": type(error).__name__}, ensure_ascii=False), file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
