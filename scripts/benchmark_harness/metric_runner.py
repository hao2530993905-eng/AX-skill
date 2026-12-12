"""Execute independent v2 metric cases, verified Runs, and reference_b validation."""
from __future__ import annotations

import copy
import importlib.metadata
import importlib.util
import inspect
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from .core import (
    GLOBAL_LOCK,
    HarnessError,
    Run,
    digest,
    inventory,
    lock,
    now,
    read_json,
    relative_file,
    require,
    sha256,
    write_json,
)
from . import macos
from .metric_gold import (
    ALL_CATALOG_METRICS,
    BUSINESS_METRIC_NAMES,
    FORMAT,
    SCHEMA_VERSION,
    STATUSES,
    UI_SUITE_METRIC,
    MetricGold,
    _merge_brand_tokens,
    _sanitize_staged_ax_document,
    f1_dependencies_sha256,
    is_ui_suite_metric,
    metric_evidence_subdir,
    seal,
    update_ui_checks,
    validate_catalogs,
)
from .report import report as generate_report
from .ui_scoring import summarize_v2_ui_metrics

_SUITE_EXCLUDE_NAMES = frozenset({".DS_Store", "__pycache__", ".pytest_cache"})
CONSECUTIVE_TIMEOUT_THRESHOLD = 3
_STATUS_SEVERITY = {
    "invalid": 5,
    "failed": 4,
    "blocked": 3,
    "skipped": 2,
    "passed": 1,
    "not_evaluated": 0,
}


def _is_timeout_result(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("timed_out") is True:
        return True
    for err in item.get("execution_errors") or ():
        if isinstance(err, dict) and err.get("stage") in {"timeout", "process_timeout"}:
            return True
    return False


def _detect_consecutive_timeout_warnings(
    results,
    *,
    threshold: int = CONSECUTIVE_TIMEOUT_THRESHOLD,
) -> list[dict]:
    warnings: list[dict] = []
    streak: list[str] = []

    def _flush() -> None:
        if len(streak) >= threshold:
            warnings.append({
                "code": "consecutive_timeouts",
                "severity": "warning",
                "threshold": threshold,
                "count": len(streak),
                "cases": list(streak),
                "message": (
                    f"连续 {len(streak)} 个用例执行超时（{', '.join(streak)}），"
                    "请检查被测应用是否卡死、弹窗阻塞、桌面锁屏或 AX/权限异常"
                ),
            })
        streak.clear()

    for item in results or ():
        if not isinstance(item, dict):
            continue
        if _is_timeout_result(item):
            streak.append(str(item.get("case_id") or item.get("id") or "unknown"))
        else:
            _flush()
    _flush()
    return warnings


def _check_pytest_available() -> None:
    if importlib.util.find_spec("pytest") is None:
        raise HarnessError(
            "缺少 pytest 依赖，无法执行独立用例；请安装 blackbox 依赖："
            "uv sync --extra blackbox  # or: pip install '.[blackbox]'"
        )


def _pytest_check_plugin_module() -> str | None:
    """Return the pytest-check plugin module name when installed so it loads under PYTEST_DISABLE_PLUGIN_AUTOLOAD=1."""
    try:
        if importlib.util.find_spec("pytest_check") is None:
            return None
    except (ImportError, ValueError):
        return None
    try:
        if importlib.util.find_spec("pytest_check.plugin") is not None:
            return "pytest_check.plugin"
    except (ImportError, ValueError):
        pass
    try:
        raw_eps = importlib.metadata.entry_points()
        eps = raw_eps.select(group="pytest11") if hasattr(raw_eps, "select") else raw_eps.get("pytest11", ())
        for ep in eps:
            mod = ep.value.split(":", 1)[0]
            if mod == "pytest_check" or mod.startswith("pytest_check."):
                return mod
    except Exception:
        pass
    return "pytest_check"


def _is_pid_alive(pid: int) -> bool:
    if type(pid) is not int or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    if os.name == "posix":
        try:
            ps = subprocess.run(
                ["/bin/ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            stat = (ps.stdout or "").strip()
            if not stat or stat.startswith("Z"):
                return False
        except (OSError, subprocess.SubprocessError):
            pass
    return True


def _reap_launched_pids(pids_file: Path, *, cache_dir=None) -> list[dict]:
    """Terminate any candidate `.app` processes recorded in `launched_pids.json` still alive after pytest."""
    if not pids_file.is_file():
        return []
    try:
        raw = read_json(pids_file)
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list) or not raw:
        return []

    alive_entries: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        pid = entry.get("pid")
        app_path = entry.get("app_path")
        if type(pid) is int and pid > 1 and isinstance(app_path, str) and app_path.strip():
            if _is_pid_alive(pid):
                alive_entries.append(entry)

    if not alive_entries:
        try:
            write_json(pids_file, [])
        except OSError:
            pass
        return []

    process_bin = None
    if sys.platform == "darwin":
        try:
            eff_cache = (
                Path(cache_dir).expanduser().resolve()
                if cache_dir is not None
                else (Path(tempfile.gettempdir()) / "benchmark-harness-bin")
            )
            process_bin = macos.build(eff_cache, names=("process",))["process"]
        except (HarnessError, OSError, subprocess.SubprocessError):
            process_bin = None

    reap_errors: list[dict] = []
    remaining: list[dict] = []
    for entry in reversed(alive_entries):
        pid = entry["pid"]
        app_path = entry["app_path"]
        if not _is_pid_alive(pid):
            continue
        if process_bin is not None:
            try:
                res = subprocess.run(
                    [process_bin, "stop", str(pid), app_path],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if res.returncode == 0 and not _is_pid_alive(pid):
                    continue
            except (OSError, subprocess.SubprocessError):
                pass
            if _is_pid_alive(pid):
                try:
                    subprocess.run(
                        [process_bin, "kill", str(pid), app_path],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
        elif os.name == "posix":
            for sig in (signal.SIGTERM, signal.SIGKILL):
                if not _is_pid_alive(pid):
                    break
                try:
                    os.kill(pid, sig)
                except OSError:
                    break

        if _is_pid_alive(pid):
            remaining.append(entry)
            reap_errors.append({
                "stage": "orphan_cleanup",
                "pid": pid,
                "app_path": app_path,
                "error": f"用例结束后仍无法终止遗留候选进程 PID {pid} ({app_path})",
            })

    try:
        write_json(pids_file, remaining)
    except OSError:
        pass
    return reap_errors


def aggregate(results) -> dict:
    metrics = {}
    for metric in BUSINESS_METRIC_NAMES:
        matching = [r for r in results if r.get("metric") == metric]
        if matching:
            counts = {s: sum(r.get("status") == s for r in matching) for s in STATUSES}
            metrics[metric] = {
                **counts,
                "total": len(matching),
                "pass_rate": round(counts["passed"] / len(matching), 4),
                "execution_errors": sum(bool(r.get("execution_errors")) for r in matching),
            }
    return metrics


def summarize_business_results(results) -> dict:
    items = [
        r
        for r in (results or [])
        if isinstance(r, dict) and r.get("metric") in BUSINESS_METRIC_NAMES
    ]
    metrics = aggregate(items)
    counts = {s: sum(r.get("status") == s for r in items) for s in STATUSES}
    total = len(items)
    execution_errors = sum(bool(r.get("execution_errors")) for r in items)
    if total == 0:
        status = "not_evaluated"
    elif counts["invalid"] > 0 or execution_errors > 0:
        status = "invalid"
    elif counts["failed"] > 0:
        status = "failed"
    elif counts["blocked"] > 0:
        status = "blocked"
    elif counts["passed"] == 0 and counts["skipped"] == total:
        status = "skipped"
    elif counts["passed"] == total:
        status = "passed"
    else:
        status = "failed"
    summary = {
        "schema_version": SCHEMA_VERSION,
        "format": FORMAT,
        "status": status,
        "total": total,
        "counts": counts,
        "execution_errors": execution_errors,
        "pass_rate": round(counts["passed"] / total, 4) if total else None,
        "metrics": metrics,
    }
    warnings = _detect_consecutive_timeout_warnings(items)
    if warnings:
        summary["warnings"] = warnings
    return summary


def summarize_ui_suite_results(results) -> dict | None:
    items = [
        r
        for r in (results or [])
        if isinstance(r, dict) and r.get("metric") == UI_SUITE_METRIC
    ]
    if not items:
        return None
    counts = {s: sum(r.get("status") == s for r in items) for s in STATUSES}
    total = len(items)
    exec_errors: list[dict] = []
    for r in items:
        raw_errs = r.get("execution_errors")
        if isinstance(raw_errs, list):
            for err in raw_errs:
                if isinstance(err, dict):
                    entry = dict(err)
                    if "case_id" not in entry and r.get("case_id") is not None:
                        entry["case_id"] = r["case_id"]
                    exec_errors.append(entry)
                else:
                    exec_errors.append({"case_id": r.get("case_id"), "error": str(err)})
        elif raw_errs:
            exec_errors.append({"case_id": r.get("case_id"), "error": str(raw_errs)})
    if counts["invalid"] > 0 or exec_errors:
        status = "invalid"
    elif counts["failed"] > 0:
        status = "failed"
    elif counts["blocked"] > 0:
        status = "blocked"
    elif counts["passed"] == 0 and counts["skipped"] == total:
        status = "skipped"
    elif counts["passed"] == total:
        status = "passed"
    else:
        status = "failed"
    return {
        "metric": UI_SUITE_METRIC,
        "status": status,
        "counts": counts,
        "total": total,
        "pass_rate": round(counts["passed"] / total, 4),
        "cases": [str(r.get("case_id") or "") for r in items],
        "execution_errors": exec_errors,
    }


def overall_execution_status(business, ui_suite) -> str:
    biz_status = (
        str(business.get("status") or "not_evaluated")
        if isinstance(business, dict)
        else "not_evaluated"
    )
    if ui_suite is None:
        return biz_status
    ui_status = (
        str(ui_suite.get("status") or "not_evaluated")
        if isinstance(ui_suite, dict)
        else "not_evaluated"
    )
    biz_total = business.get("total", 0) if isinstance(business, dict) else 0
    if not isinstance(biz_total, int) or isinstance(biz_total, bool):
        biz_total = 0
    if biz_total == 0:
        return ui_status
    if _STATUS_SEVERITY.get(ui_status, 4) > _STATUS_SEVERITY.get(biz_status, 4):
        return ui_status
    return biz_status


def _terminate(process, *, dump_traceback: bool = True):
    if process.poll() is not None:
        return
    if dump_traceback and os.name == "posix" and hasattr(signal, "SIGUSR1"):
        try:
            os.kill(process.pid, signal.SIGUSR1)
        except OSError:
            pass
        else:
            try:
                process.wait(timeout=0.35)
                return
            except subprocess.TimeoutExpired:
                pass
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
    else:
        process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                return
        else:
            process.kill()
        process.wait(timeout=3)


def _extract_timeout_traceback(log_path: Path, *, max_chars: int = 4000) -> str | None:
    if not log_path.is_file():
        return None
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    banner = "[harness] case "
    search_start = text.rfind(banner)
    section = text[search_start:] if search_start >= 0 else text
    markers = ("Current thread 0x", "Thread 0x", "Timeout (")
    positions = [section.find(marker) for marker in markers if marker in section]
    if not positions:
        return None
    excerpt = section[min(positions):].strip()
    if not excerpt:
        return None
    if len(excerpt) > max_chars:
        excerpt = excerpt[:max_chars] + "\n...[truncated]"
    return excerpt


def _select_cases(gold: MetricGold, metrics=None, case_ids=None):
    if metrics:
        candidate_metrics = list(metrics)
        require(
            len(candidate_metrics) == len(set(candidate_metrics))
            and set(candidate_metrics) <= gold.catalogs.keys(),
            "指标重复或尚未生成",
        )
    else:
        candidate_metrics = [m for m in ALL_CATALOG_METRICS if m in gold.catalogs]
        for extra in gold.catalogs:
            if extra not in candidate_metrics:
                candidate_metrics.append(extra)
        require(bool(candidate_metrics), "指标重复或尚未生成")
    all_cases = [c for m in candidate_metrics for c in gold.catalogs[m]["cases"]]
    known = {c["id"] for c in all_cases}
    require(not case_ids or set(case_ids) <= known, "选中了未知用例")
    selected = [c for c in all_cases if not case_ids or c["id"] in case_ids]
    require(selected, "没有可执行用例")
    if metrics:
        selected_metrics = candidate_metrics
    elif case_ids:
        matched_metric_set = {c["metric"] for c in selected}
        selected_metrics = [m for m in candidate_metrics if m in matched_metric_set]
    else:
        selected_metrics = candidate_metrics
    return selected_metrics, selected


select_cases = _select_cases


def _resolve_source_suite(gold: MetricGold, metric: str, node: str, tests_root=None) -> Path:
    rel_file = node.split("::")[0]
    if tests_root:
        root = Path(tests_root).expanduser().resolve()
        metric_dir = root / metric
        if (metric_dir / rel_file).is_file():
            return metric_dir
        if (root / rel_file).is_file():
            return root
        require(False, f"候选操作脚本不存在：{metric_dir / rel_file}")
    suite_dir = gold.path / "suites" / metric
    require((suite_dir / rel_file).is_file(), f"候选操作脚本不存在：{suite_dir / rel_file}")
    return suite_dir


def _reference_screenshots_dir(gold: MetricGold) -> Path | None:
    image_paths: list[Path] = []
    for check in gold.ui.values():
        for image in (check.get("u2") or {}).get("reference_images") or []:
            rel = image.get("path") if isinstance(image, dict) else None
            if not isinstance(rel, str) or not rel:
                continue
            resolved = relative_file(gold.path, rel)
            if resolved.is_file():
                image_paths.append(resolved)
    if image_paths:
        if len(image_paths) == 1:
            return image_paths[0].parent
        return Path(os.path.commonpath([str(p.parent) for p in image_paths]))
    ui_dir = gold.path / "evidence/ui"
    if ui_dir.is_dir() and any(ui_dir.rglob("*.png")):
        return ui_dir
    return None


def _scan_ui_capture_dir(ui_capture_dir: Path) -> dict[str, dict]:
    found: dict[str, dict] = {}
    if not ui_capture_dir.is_dir():
        return found
    for child in sorted(ui_capture_dir.iterdir()):
        meta_file = child / "capture.json"
        if child.is_dir() and meta_file.is_file():
            try:
                data = read_json(meta_file)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                cid = data.get("check_id") or child.name
                found[str(cid)] = data
    return found


def _compute_tests_root_sha256(gold: MetricGold, selected_cases: list[dict], tests_root) -> str | None:
    if not tests_root:
        return None
    per_metric: dict[str, dict[str, str]] = {}
    seen_metrics: set[str] = set()
    for case in selected_cases:
        metric = case["metric"]
        if metric in seen_metrics:
            continue
        seen_metrics.add(metric)
        node = case["test"].removeprefix(f"suites/{metric}/")
        src_dir = _resolve_source_suite(gold, metric, node, tests_root=tests_root)
        per_metric[metric] = inventory(src_dir, exclude_names=_SUITE_EXCLUDE_NAMES)
    return digest(per_metric)


def _execute_single_case(
    gold: MetricGold,
    case: dict,
    candidate: Path,
    work: Path,
    *,
    tests_root=None,
    pytest_args=None,
    cache_dir=None,
    capture_ui_ref: bool = False,
    inspect_draft: bool = False,
    allow_validated: bool = False,
) -> dict:
    metric = case["metric"]
    work.mkdir(parents=True, exist_ok=True)
    result_path = work / "result.json"
    toolkit_path = work / "toolkit-results.json"
    ui_capture_dir = work / "ui"
    launched_pids_path = work / "launched_pids.json"

    node = case["test"].removeprefix(f"suites/{metric}/")
    gold_suite = gold.path / "suites" / metric
    require(gold_suite.is_dir(), f"{metric} 测试套件目录缺失：{gold_suite}")
    override_suite = (
        _resolve_source_suite(gold, metric, node, tests_root=tests_root)
        if tests_root
        else None
    )
    if override_suite is None:
        rel_file = node.split("::")[0]
        require((gold_suite / rel_file).is_file(), f"候选操作脚本不存在：{gold_suite / rel_file}")
    suite_root = work / "suite"
    if suite_root.exists():
        shutil.rmtree(suite_root)
    # Always copy Gold's suite (preserving built-in fixtures/) first, then overlay --tests DIR on top.
    shutil.copytree(
        gold_suite,
        suite_root,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".DS_Store"),
    )
    if override_suite is not None:
        shutil.copytree(
            override_suite,
            suite_root,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".DS_Store"),
            dirs_exist_ok=True,
        )
    source_suite = override_suite if override_suite is not None else gold_suite
    source_files = inventory(suite_root, exclude_names=_SUITE_EXCLUDE_NAMES)

    scripts = str(Path(__file__).resolve().parents[1])
    env = {
        **os.environ,
        "APP_PATH": str(candidate),
        "GOLD_DIR": str(gold.path),
        "GOLD_CASE_JSON": json.dumps(case, ensure_ascii=False),
        "GOLD_CASE_RESULT": str(result_path),
        "GOLD_CASE_LOG": str(work / "pytest.log"),
        "GOLD_UI_CAPTURE_DIR": str(ui_capture_dir),
        "GOLD_LAUNCHED_PIDS_FILE": str(launched_pids_path),
        "BLACKBOX_RESULTS_FILE": str(toolkit_path),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONFAULTHANDLER": "1",
        "PYTHONPATH": os.pathsep.join([scripts, str(suite_root)]),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    effective_capture_ui_ref = bool(capture_ui_ref and is_ui_suite_metric(metric))
    required_formal_metrics = (
        ALL_CATALOG_METRICS
        if UI_SUITE_METRIC in gold.catalogs
        else BUSINESS_METRIC_NAMES
    )
    allowed_formal_states = {"validated", "frozen"} if allow_validated else {"frozen"}
    ui_checks_ready = (
        UI_SUITE_METRIC not in required_formal_metrics
        or (hasattr(gold, "ui_owned_checks") and bool(gold.ui_owned_checks()))
    )
    all_formal_ready = (
        not effective_capture_ui_ref
        and not inspect_draft
        and set(required_formal_metrics) <= gold.catalogs.keys()
        and all(
            gold.manifest.get("metrics", {}).get(m, {}).get("status") in allowed_formal_states
            for m in required_formal_metrics
        )
        and ui_checks_ready
    )
    if all_formal_ready:
        env.pop("GOLD_INSPECT_DRAFT", None)
    else:
        env["GOLD_INSPECT_DRAFT"] = "1"
    if allow_validated:
        env["GOLD_ALLOW_VALIDATED"] = "1"
    else:
        env.pop("GOLD_ALLOW_VALIDATED", None)
    if effective_capture_ui_ref:
        env["GOLD_CAPTURE_UI_REF"] = "1"
    else:
        env.pop("GOLD_CAPTURE_UI_REF", None)
    if cache_dir is not None:
        env["HARNESS_CACHE_DIR"] = str(Path(cache_dir).expanduser().resolve())
    ref_dir = _reference_screenshots_dir(gold)
    if ref_dir is not None:
        env["OFFICIAL_SCREENSHOTS_DIR"] = str(ref_dir)

    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "benchmark_harness.testkit.plugin",
        "-p",
        "benchmark_harness.metric_plugin",
    ]
    pytest_check_plugin = _pytest_check_plugin_module()
    if pytest_check_plugin:
        command.extend(["-p", pytest_check_plugin])
    extra_pytest_args = [str(arg) for arg in (pytest_args or ())]
    command.extend([node, *extra_pytest_args])

    write_json(
        work / "command.json",
        {
            "command": command,
            "pytest_args": extra_pytest_args,
            "cwd": str(suite_root),
            "started_at": now(),
        },
    )
    reap_errors: list[dict] = []
    case_timeout = case.get("timeout", 120)
    timed_out = False
    log_path = work / "pytest.log"
    log_path.write_text("", encoding="utf-8")
    try:
        with log_path.open("a", encoding="utf-8") as log_handle:
            process = subprocess.Popen(
                command,
                cwd=suite_root,
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                code = process.wait(timeout=case_timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                log_handle.flush()
                log_handle.write(
                    f"\n[harness] case {case['id']} timed out after {case_timeout}s; "
                    "sending SIGUSR1 for Python traceback dump\n"
                )
                log_handle.flush()
                _terminate(process)
                code = None
                try:
                    prior = read_json(result_path) if result_path.exists() else {}
                except (OSError, ValueError):
                    prior = {}
                if not isinstance(prior, dict):
                    prior = {}
                hung_stage = prior.get("last_stage") or prior.get("stage") or "import"
                stages = prior.get("stages") if isinstance(prior.get("stages"), list) else []
                call_completed = (
                    prior.get("stage") == "call"
                    and prior.get("status") not in (None, "not_evaluated")
                )
                if call_completed:
                    prior.setdefault("execution_errors", []).append({
                        "stage": "process_timeout",
                        "hung_stage": hung_stage,
                        "error": f"业务阶段已结束，但进程未在时限内清理完成（停滞阶段: {hung_stage}，超时阈值: {case_timeout}s）",
                    })
                    prior["timed_out"] = True
                    prior["timeout_stage"] = hung_stage
                    prior["last_stage"] = hung_stage
                    if stages:
                        prior["stages"] = stages
                else:
                    prior = {
                        "status": "invalid",
                        "stage": hung_stage,
                        "last_stage": hung_stage,
                        "stages": stages,
                        "timed_out": True,
                        "timeout_stage": hung_stage,
                        "execution_errors": [
                            {
                                "stage": "timeout",
                                "hung_stage": hung_stage,
                                "error": (
                                    f"用例执行超时（停滞阶段: {hung_stage}，超时阈值: {case_timeout}s）；"
                                    "仅终止本次进程组"
                                ),
                            }
                        ],
                        "message": (
                            f"用例执行超时（停滞阶段: {hung_stage}，超时阈值: {case_timeout}s）；"
                            "仅终止本次进程组"
                        ),
                    }
                write_json(result_path, prior)
    finally:
        reap_errors = _reap_launched_pids(launched_pids_path, cache_dir=cache_dir)

    record = (
        read_json(result_path)
        if result_path.exists()
        else {
            "status": "invalid",
            "execution_errors": [],
            "message": "pytest 未生成执行结果，请查看 pytest.log",
        }
    )
    if timed_out:
        tb_excerpt = _extract_timeout_traceback(work / "pytest.log")
        if tb_excerpt:
            record["timeout_traceback"] = tb_excerpt
            existing_msg = str(record.get("message") or "")
            if tb_excerpt not in existing_msg:
                record["message"] = f"{existing_msg}\n\n{tb_excerpt}".strip()
    if code not in (0, None) and record.get("status") == "passed" and not record.get("execution_errors"):
        record["execution_errors"] = [{"stage": "process", "error": f"pytest exit={code}"}]
    if reap_errors:
        record.setdefault("execution_errors", []).extend(reap_errors)

    scanned_caps = _scan_ui_capture_dir(ui_capture_dir)
    raw_record_caps = record.get("ui_captures") if isinstance(record.get("ui_captures"), dict) else {}
    if record.get("status") == "invalid":
        ignored_ids = sorted(set(map(str, scanned_caps)) | set(map(str, raw_record_caps)))
        record["ui_captures"] = {}
        if ignored_ids:
            record["ignored_ui_captures"] = ignored_ids
    else:
        merged_caps = {**scanned_caps, **raw_record_caps}
        record["ui_captures"] = merged_caps

    record.update(
        case_id=case["id"],
        metric=metric,
        log=str(work / "pytest.log"),
        pytest_exit_code=code,
        test_root=str(source_suite),
        test_files=source_files,
    )
    write_json(result_path, record)
    return record


def _merge_case_ui_captures(
    all_ui_captures: dict[str, dict],
    capture_owners: dict[str, str],
    case_id: str,
    case_captures: dict | None,
) -> None:
    """Merge one case's UI captures into run-level dict; reject duplicate check_id across cases."""
    for cid, cap in (case_captures or {}).items():
        cid_str = str(cid)
        prev_owner = capture_owners.get(cid_str)
        if prev_owner is not None and prev_owner != case_id:
            raise HarnessError(
                f"跨用例重复捕获 UI 检查点 check_id={cid_str!r}："
                f"已在用例 {prev_owner} 捕获，又在用例 {case_id} 中重复捕获；"
                "请为不同用例使用唯一的 check_id"
            )
        capture_owners[cid_str] = case_id
        all_ui_captures[cid_str] = cap


def _sanitize_archived_path_str(raw_path: str, *, gold_path: Path) -> str:
    """Relativize paths inside gold_path or redact host-machine directories to basename."""
    p = Path(raw_path)
    if p.is_absolute():
        try:
            resolved = p.resolve()
            if resolved.is_relative_to(gold_path.resolve()):
                return resolved.relative_to(gold_path.resolve()).as_posix()
        except OSError:
            pass
        return p.name or "redacted"
    return raw_path


def _sanitize_archived_command(command_doc: dict, *, metric: str, gold_path: Path) -> dict:
    """Sanitize archived command.json so host executable and temp cwd never leak into Gold exports."""
    sanitized = copy.deepcopy(command_doc) if isinstance(command_doc, dict) else {}
    raw_cmd = sanitized.get("command")
    if isinstance(raw_cmd, list):
        clean_cmd = []
        for idx, token in enumerate(raw_cmd):
            if not isinstance(token, str):
                clean_cmd.append(token)
                continue
            if idx == 0:
                clean_cmd.append(Path(token).name or "python3")
            elif Path(token).is_absolute():
                clean_cmd.append(_sanitize_archived_path_str(token, gold_path=gold_path))
            else:
                clean_cmd.append(token)
        sanitized["command"] = clean_cmd
    raw_pytest_args = sanitized.get("pytest_args")
    if isinstance(raw_pytest_args, list):
        sanitized["pytest_args"] = [
            _sanitize_archived_path_str(token, gold_path=gold_path)
            if isinstance(token, str) and Path(token).is_absolute()
            else token
            for token in raw_pytest_args
        ]
    sanitized["cwd"] = f"suites/{metric}"
    return sanitized


def _sanitize_archived_ui_capture(
    cid: str,
    cap: dict,
    *,
    gold_ui: dict,
    gold_path: Path,
) -> dict:
    """Relativize archived validation ui_captures artifact paths to Gold package-relative paths."""
    item = copy.deepcopy(cap)
    gold_check = gold_ui.get(cid) if isinstance(gold_ui, dict) else None

    def _gold_ax_entry(ax_key: str) -> dict | None:
        if not isinstance(gold_check, dict):
            return None
        if ax_key in ("ax", "final_ax"):
            s1_ev = (gold_check.get("s1") or {}).get("evidence")
            if isinstance(s1_ev, dict) and isinstance(s1_ev.get("ax"), str) and s1_ev["ax"]:
                entry = {"path": s1_ev["ax"]}
                if isinstance(s1_ev.get("sha256"), str) and s1_ev["sha256"]:
                    entry["sha256"] = s1_ev["sha256"]
                return entry
        elif ax_key == "before_ax":
            u1_before = (gold_check.get("u1") or {}).get("before_ax")
            if isinstance(u1_before, dict) and isinstance(u1_before.get("path"), str) and u1_before["path"]:
                entry = {"path": u1_before["path"]}
                if isinstance(u1_before.get("sha256"), str) and u1_before["sha256"]:
                    entry["sha256"] = u1_before["sha256"]
                return entry
        return None

    for ax_key in ("ax", "before_ax", "final_ax"):
        ref = item.get(ax_key)
        if ref is None:
            continue
        mapped = _gold_ax_entry(ax_key)
        if isinstance(ref, dict) and isinstance(ref.get("path"), str):
            if mapped is not None:
                item[ax_key] = {**ref, **mapped}
            else:
                item[ax_key] = {**ref, "path": _sanitize_archived_path_str(ref["path"], gold_path=gold_path)}
        elif isinstance(ref, dict) and isinstance(ref.get("roots"), list):
            item[ax_key] = _sanitize_staged_ax_document(ref)
        elif isinstance(ref, str):
            if mapped is not None:
                item[ax_key] = mapped["path"]
            else:
                item[ax_key] = _sanitize_archived_path_str(ref, gold_path=gold_path)

    raw_samples = item.get("samples")
    if isinstance(raw_samples, list):
        for sample in raw_samples:
            if not isinstance(sample, dict) or "ax" not in sample:
                continue
            s_ax = sample.get("ax")
            if isinstance(s_ax, dict) and isinstance(s_ax.get("path"), str):
                sample["ax"] = {
                    **s_ax,
                    "path": _sanitize_archived_path_str(s_ax["path"], gold_path=gold_path),
                }
            elif isinstance(s_ax, dict) and isinstance(s_ax.get("roots"), list):
                sample["ax"] = _sanitize_staged_ax_document(s_ax)
            elif isinstance(s_ax, str):
                sample["ax"] = _sanitize_archived_path_str(s_ax, gold_path=gold_path)

    gold_imgs = (
        (gold_check.get("u2") or {}).get("reference_images") or []
        if isinstance(gold_check, dict)
        else []
    )
    gold_imgs_by_sha = {
        img["sha256"]: img
        for img in gold_imgs
        if isinstance(img, dict) and isinstance(img.get("sha256"), str) and isinstance(img.get("path"), str)
    }
    raw_imgs = item.get("images")
    if isinstance(raw_imgs, list):
        clean_imgs = []
        for idx, img in enumerate(raw_imgs):
            if isinstance(img, dict) and isinstance(img.get("path"), str):
                matched = None
                if isinstance(img.get("sha256"), str) and img["sha256"] in gold_imgs_by_sha:
                    matched = gold_imgs_by_sha[img["sha256"]]
                elif idx < len(gold_imgs) and isinstance(gold_imgs[idx], dict) and isinstance(gold_imgs[idx].get("path"), str):
                    matched = gold_imgs[idx]
                if matched is not None:
                    clean_imgs.append({**img, "path": matched["path"]})
                else:
                    clean_imgs.append({**img, "path": _sanitize_archived_path_str(img["path"], gold_path=gold_path)})
            elif isinstance(img, str):
                if idx < len(gold_imgs) and isinstance(gold_imgs[idx], dict) and isinstance(gold_imgs[idx].get("path"), str):
                    clean_imgs.append(gold_imgs[idx]["path"])
                else:
                    clean_imgs.append(_sanitize_archived_path_str(img, gold_path=gold_path))
            else:
                clean_imgs.append(img)
        item["images"] = clean_imgs
    return item


def _sanitize_archived_result(
    result: dict,
    *,
    metric: str,
    gold_ui: dict,
    gold_path: Path,
) -> dict:
    """Sanitize a case result record before writing into benchmark_gold/evidence/ or validation/."""
    clean = copy.deepcopy(result)
    case_id = str(clean.get("case_id", ""))
    evidence_subdir = metric_evidence_subdir(metric)
    if "log" in clean:
        clean["log"] = f"evidence/{evidence_subdir}/{case_id}/pytest.log"
    if "test_root" in clean:
        clean["test_root"] = f"suites/{metric}"
    raw_caps = clean.get("ui_captures")
    if isinstance(raw_caps, dict):
        clean["ui_captures"] = {
            str(cid): (
                _sanitize_archived_ui_capture(str(cid), cap, gold_ui=gold_ui, gold_path=gold_path)
                if isinstance(cap, dict)
                else cap
            )
            for cid, cap in raw_caps.items()
        }
    return clean


def _sanitize_app_scoped_path(raw_value: str, *, raw_app_path: str | None = None) -> str:
    """Strip host directory prefixes from an app bundle path or bundle-internal executable path."""
    if not raw_value:
        return raw_value
    normalized = raw_value.replace("\\", "/")
    p = Path(normalized)
    if not (normalized.startswith(("/", "~")) or p.is_absolute()):
        return raw_value

    if isinstance(raw_app_path, str) and raw_app_path.strip():
        app_candidates: list[Path] = []
        raw_p = Path(raw_app_path.replace("\\", "/"))
        if raw_p.is_absolute():
            app_candidates.append(raw_p)
            try:
                resolved_app = raw_p.resolve()
                if resolved_app not in app_candidates:
                    app_candidates.append(resolved_app)
            except OSError:
                pass
        val_candidates: list[Path] = [p]
        try:
            resolved_val = p.resolve()
            if resolved_val not in val_candidates:
                val_candidates.append(resolved_val)
        except OSError:
            pass
        for vp in val_candidates:
            for ap in app_candidates:
                if vp == ap:
                    return ap.name or "redacted"
                try:
                    rel = vp.relative_to(ap)
                    rel_posix = rel.as_posix()
                    if rel_posix and rel_posix != ".":
                        return f"{ap.name}/{rel_posix}" if ap.name else rel_posix
                    return ap.name or "redacted"
                except ValueError:
                    continue

    parts = p.parts
    app_indices = [idx for idx, part in enumerate(parts) if part.endswith(".app")]
    if app_indices:
        contents_indices = [
            idx for idx in app_indices if idx + 1 < len(parts) and parts[idx + 1] == "Contents"
        ]
        best_idx = contents_indices[-1] if contents_indices else app_indices[-1]
        return "/".join(parts[best_idx:])

    trimmed = normalized.rstrip("/")
    return Path(trimmed).name or "redacted"


def _host_prefix_candidates(raw_app_path: str | None) -> list[tuple[str, str]]:
    """Build longest-first host directory replacement pairs from an app's absolute path."""
    if not isinstance(raw_app_path, str) or not raw_app_path.strip():
        return []
    pairs: dict[str, str] = {}
    raw_p = Path(raw_app_path.replace("\\", "/"))
    candidates: list[Path] = []
    if raw_p.is_absolute():
        candidates.append(raw_p)
        try:
            resolved = raw_p.resolve()
            if resolved not in candidates:
                candidates.append(resolved)
        except OSError:
            pass
    for ap in candidates:
        app_str = ap.as_posix().rstrip("/")
        if app_str and ap.name:
            pairs[app_str] = ap.name
        parent_str = ap.parent.as_posix().rstrip("/")
        if parent_str and parent_str != "/":
            pairs[parent_str + "/"] = ""
    return sorted(pairs.items(), key=lambda item: len(item[0]), reverse=True)


def _sanitize_code_signature(raw_sig: str, *, raw_app_path: str | None = None) -> str:
    """Scrub host absolute paths from `codesign -d --verbose=4` output while preserving metadata."""
    if not raw_sig:
        return raw_sig
    prefix_replacements = _host_prefix_candidates(raw_app_path)
    out_lines: list[str] = []
    for raw_line in raw_sig.splitlines(keepends=True):
        if raw_line.endswith("\r\n"):
            body, ending = raw_line[:-2], "\r\n"
        elif raw_line.endswith("\n"):
            body, ending = raw_line[:-1], "\n"
        else:
            body, ending = raw_line, ""

        key, sep, val = body.partition("=")
        if sep and key.strip() and (val.startswith(("/", "~")) or Path(val).is_absolute()):
            body = f"{key}={_sanitize_app_scoped_path(val, raw_app_path=raw_app_path)}"
        elif body.startswith(("/", "~")):
            path_part, colon, rest = body.partition(": ")
            if colon:
                body = f"{_sanitize_app_scoped_path(path_part, raw_app_path=raw_app_path)}: {rest}"
            else:
                body = _sanitize_app_scoped_path(body, raw_app_path=raw_app_path)

        for old, new in prefix_replacements:
            if old in body:
                body = body.replace(old, new)
        out_lines.append(body + ending)
    return "".join(out_lines)


def _sanitize_archived_reference(identity: dict) -> dict:
    """Redact host-machine absolute directory prefixes from validation/<metric>.json reference identity."""
    if not isinstance(identity, dict):
        return copy.deepcopy(identity)
    clean = copy.deepcopy(identity)
    raw_path = (
        clean.get("path")
        if isinstance(clean.get("path"), str) and clean.get("path")
        else (clean.get("app_path") if isinstance(clean.get("app_path"), str) else None)
    )
    prefix_replacements = _host_prefix_candidates(raw_path)

    def _scrub(key: str | None, val):
        if isinstance(val, str):
            if not val:
                return val
            if key in {"path", "app_path"}:
                return Path(val.replace("\\", "/").rstrip("/")).name or "reference_b.app"
            if key == "code_signature":
                return _sanitize_code_signature(val, raw_app_path=raw_path)
            if val.startswith(("/", "~")) or Path(val).is_absolute():
                return _sanitize_app_scoped_path(val, raw_app_path=raw_path)
            out = val
            for old, new in prefix_replacements:
                if old in out:
                    out = out.replace(old, new)
            return out
        if isinstance(val, dict):
            return {k: _scrub(k, v) for k, v in val.items()}
        if isinstance(val, list):
            return [_scrub(None, item) for item in val]
        return val

    return {k: _scrub(k, v) for k, v in clean.items()}


def run_cases(
    gold,
    candidate,
    output,
    *,
    metrics=None,
    case_ids=None,
    tests_root=None,
    pytest_args=None,
    cache_dir=None,
    capture_ui_ref=False,
) -> dict:
    _check_pytest_available()
    _, selected = _select_cases(gold, metrics=metrics, case_ids=case_ids)
    candidate_path = Path(candidate).expanduser().resolve()
    require(candidate_path.is_dir() and (candidate_path / "Contents/Info.plist").is_file(), "candidate 须为现存 .app")
    output_dir = Path(output).expanduser().resolve() / ("metric-run-" + uuid.uuid4().hex)
    output_dir.mkdir(parents=True)
    results = []
    all_ui_captures: dict[str, dict] = {}
    capture_owners: dict[str, str] = {}
    with lock(GLOBAL_LOCK):
        for case in selected:
            work = output_dir / case["id"]
            record = _execute_single_case(
                gold,
                case,
                candidate_path,
                work,
                tests_root=tests_root,
                pytest_args=pytest_args,
                cache_dir=cache_dir,
                capture_ui_ref=capture_ui_ref,
            )
            results.append(record)
            if record.get("status") != "invalid":
                _merge_case_ui_captures(
                    all_ui_captures,
                    capture_owners,
                    case["id"],
                    record.get("ui_captures"),
                )
            interim_business = summarize_business_results(results)
            interim_ui_suite = summarize_ui_suite_results(results)
            interim_warnings = _detect_consecutive_timeout_warnings(results)
            interim_payload = {
                "candidate": str(candidate_path),
                "results": results,
                "metrics": interim_business["metrics"],
                "business": interim_business,
                "warnings": interim_warnings,
                "ui_captures": all_ui_captures,
            }
            if interim_ui_suite is not None:
                interim_payload["ui_suite"] = interim_ui_suite
                interim_payload["overall_status"] = overall_execution_status(
                    interim_business, interim_ui_suite
                )
            write_json(output_dir / "results.json", interim_payload)
    business = summarize_business_results(results)
    ui_suite = summarize_ui_suite_results(results)
    run_warnings = _detect_consecutive_timeout_warnings(results)
    output_payload = {
        "candidate": str(candidate_path),
        "output": str(output_dir),
        "results": results,
        "metrics": business["metrics"],
        "business": business,
        "warnings": run_warnings,
        "ui_captures": all_ui_captures,
    }
    if ui_suite is not None:
        output_payload["ui_suite"] = ui_suite
        output_payload["overall_status"] = overall_execution_status(business, ui_suite)
    return output_payload


def _relativize_artifact(
    raw_path,
    run_root: Path,
    *,
    allowed_dir: Path | None = None,
) -> tuple[str, str] | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        run_root_resolved = run_root.resolve()
        p = Path(raw_path).expanduser()
        if not p.is_absolute():
            candidate = relative_file(run_root_resolved, raw_path)
            resolved = candidate.resolve()
        else:
            if p.is_symlink():
                return None
            for base in (run_root, run_root_resolved):
                if p.is_relative_to(base):
                    rel_raw = p.relative_to(base).as_posix()
                    if rel_raw and rel_raw != ".":
                        relative_file(base, rel_raw)
                    break
            resolved = p.resolve()
        if not resolved.is_file() or not resolved.is_relative_to(run_root_resolved):
            return None
        if allowed_dir is not None and not resolved.is_relative_to(allowed_dir.resolve()):
            return None
        rel = resolved.relative_to(run_root_resolved).as_posix()
        relative_file(run_root_resolved, rel)
        return rel, sha256(resolved)
    except (HarnessError, OSError, TypeError, ValueError):
        return None


def _normalize_case_ui_captures(
    captures: dict,
    run_root: Path,
    *,
    case_ui_dir: Path | None = None,
) -> tuple[dict, list[dict]]:
    normalized_caps: dict[str, dict] = {}
    artifacts: list[dict] = []
    seen: set[str] = set()

    def _track(rel: str, digest_hex: str):
        if rel not in seen:
            seen.add(rel)
            artifacts.append({"path": rel, "sha256": digest_hex})

    def _normalize_ax_ref(ref, item: dict):
        if ref is None:
            return None
        if isinstance(ref, dict):
            if isinstance(ref.get("roots"), list):
                return ref
            if "path" in ref and ref["path"] is not None:
                rel_info = _relativize_artifact(ref["path"], run_root, allowed_dir=case_ui_dir)
                if rel_info is not None:
                    rel, digest_hex = rel_info
                    _track(rel, digest_hex)
                    return {"path": rel, "sha256": digest_hex}
                item["capture_status"] = "invalid_path"
                return None
            return ref
        if isinstance(ref, str):
            rel_info = _relativize_artifact(ref, run_root, allowed_dir=case_ui_dir)
            if rel_info is not None:
                rel, digest_hex = rel_info
                _track(rel, digest_hex)
                return {"path": rel, "sha256": digest_hex}
            item["capture_status"] = "invalid_path"
            return None
        return ref

    for cid, cap in (captures or {}).items():
        if not isinstance(cap, dict):
            continue
        item = copy.deepcopy(cap)
        for ax_key in ("ax", "before_ax", "final_ax"):
            if ax_key in item:
                item[ax_key] = _normalize_ax_ref(item.get(ax_key), item)
        if isinstance(item.get("samples"), list):
            for sample in item["samples"]:
                if isinstance(sample, dict) and "ax" in sample:
                    sample["ax"] = _normalize_ax_ref(sample.get("ax"), item)
        norm_imgs = []
        for img in item.get("images") or []:
            if isinstance(img, dict) and "path" in img and img["path"] is not None:
                rel_info = _relativize_artifact(img["path"], run_root, allowed_dir=case_ui_dir)
                if rel_info is not None:
                    rel, digest_hex = rel_info
                    norm_imgs.append({**img, "path": rel, "sha256": digest_hex})
                    _track(rel, digest_hex)
                else:
                    item["capture_status"] = "invalid_path"
            elif isinstance(img, str):
                rel_info = _relativize_artifact(img, run_root, allowed_dir=case_ui_dir)
                if rel_info is not None:
                    rel, digest_hex = rel_info
                    norm_imgs.append({"path": rel, "sha256": digest_hex})
                    _track(rel, digest_hex)
                else:
                    item["capture_status"] = "invalid_path"
        item["images"] = norm_imgs
        normalized_caps[str(cid)] = item
    return normalized_caps, artifacts


def _snapshot_gold(gold: MetricGold, target_dir: Path) -> dict[str, str]:
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(gold.path / "manifest.json", target_dir / "manifest.json")
    gold_files = dict(gold.manifest["files"])
    for rel in sorted(gold_files):
        src = relative_file(gold.path, rel)
        dst = relative_file(target_dir, rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return gold_files


def execute_run(
    gold,
    candidate,
    output_root,
    *,
    mode="test",
    candidate_source="explicit_candidate",
    metrics=None,
    case_ids=None,
    tests_root=None,
    pytest_args=None,
    cache_dir=None,
    inspect_draft=False,
    allow_validated=False,
    results_file=None,
) -> tuple[Run, dict, dict]:
    """Execute v2 metric cases inside a verified, hash-chained Run directory and generate report.html."""
    _check_pytest_available()
    selected_metrics, selected_cases_objs = _select_cases(gold, metrics=metrics, case_ids=case_ids)
    selected_case_ids = [c["id"] for c in selected_cases_objs]
    identity = macos.app_identity(candidate)
    candidate_path = Path(identity["path"])
    candidate_relation = gold.candidate_relation(identity)
    resolved_tests_root = str(Path(tests_root).expanduser().resolve()) if tests_root else None
    tests_root_sha256 = _compute_tests_root_sha256(gold, selected_cases_objs, tests_root)
    normalized_pytest_args = [str(arg) for arg in (pytest_args or ())]
    prefix = "blackbox" if mode == "blackbox" else "run"

    with lock(GLOBAL_LOCK):
        run = Run.create(
            output_root,
            identity,
            candidate_source=candidate_source,
            mode=mode,
            prefix=prefix,
        )
        completed_cases = 0
        try:
            run.manifest.update({
                "state": "testing",
                "candidate_relation": candidate_relation,
                "gold": gold.summary(),
                "selected_metrics": selected_metrics,
                "selected_cases": selected_case_ids,
                "tests_root": resolved_tests_root,
                "tests_root_sha256": tests_root_sha256,
                "pytest_args": normalized_pytest_args,
                "inspect_draft": bool(inspect_draft),
                "allow_validated": bool(allow_validated),
            })
            run.save()

            gold_snapshot_dir = run.path / "gold"
            gold_files = _snapshot_gold(gold, gold_snapshot_dir)
            snapshot_gold = MetricGold(gold_snapshot_dir)
            run.event(
                "gold_snapshotted",
                gold_id=snapshot_gold.manifest["gold_id"],
                version=snapshot_gold.manifest["version"],
                status=snapshot_gold.manifest["status"],
                manifest_sha256=snapshot_gold.hash,
                file_count=len(gold_files),
                artifacts=[{"path": "gold/manifest.json", "sha256": snapshot_gold.hash}],
            )
            run.event(
                "run_started",
                mode=mode,
                candidate_relation=candidate_relation,
                selected_metrics=selected_metrics,
                selected_cases=selected_case_ids,
                inspect_draft=bool(inspect_draft),
                allow_validated=bool(allow_validated),
                tests_root=resolved_tests_root,
                tests_root_present=resolved_tests_root is not None,
                tests_root_sha256=tests_root_sha256,
                pytest_args=normalized_pytest_args,
                gold_manifest_sha256=snapshot_gold.hash,
            )

            results: list[dict] = []
            all_ui_captures: dict[str, dict] = {}
            capture_owners: dict[str, str] = {}
            timeout_streak: list[str] = []
            streak_warned = False
            for case in selected_cases_objs:
                work = run.path / "cases" / case["id"]
                record = _execute_single_case(
                    snapshot_gold,
                    case,
                    candidate_path,
                    work,
                    tests_root=tests_root,
                    pytest_args=normalized_pytest_args,
                    cache_dir=cache_dir,
                    capture_ui_ref=False,
                    inspect_draft=bool(inspect_draft),
                    allow_validated=bool(allow_validated),
                )
                if record.get("status") == "invalid":
                    norm_caps: dict[str, dict] = {}
                    ui_artifacts: list[dict] = []
                    record["ui_captures"] = {}
                else:
                    norm_caps, ui_artifacts = _normalize_case_ui_captures(
                        record.get("ui_captures") or {},
                        run.path,
                        case_ui_dir=work / "ui",
                    )
                    record["ui_captures"] = norm_caps
                record["log"] = f"cases/{case['id']}/pytest.log"

                sibling_artifacts: list[dict] = []
                for filename in ("command.json", "pytest.log", "toolkit-results.json"):
                    fpath = work / filename
                    if fpath.is_file():
                        sibling_artifacts.append({
                            "path": f"cases/{case['id']}/{filename}",
                            "sha256": sha256(fpath),
                        })
                record["artifacts"] = {Path(item["path"]).name: item for item in sibling_artifacts}
                write_json(work / "result.json", record)

                case_artifacts: list[dict] = [
                    *sibling_artifacts,
                    {"path": f"cases/{case['id']}/result.json", "sha256": sha256(work / "result.json")},
                    *ui_artifacts,
                ]

                if record.get("status") != "invalid":
                    _merge_case_ui_captures(
                        all_ui_captures,
                        capture_owners,
                        case["id"],
                        norm_caps,
                    )

                run.event(
                    "case_executed",
                    case_id=case["id"],
                    metric=case["metric"],
                    status=record["status"],
                    pytest_exit_code=record.get("pytest_exit_code"),
                    execution_errors=record.get("execution_errors", []),
                    artifacts=case_artifacts,
                )
                if _is_timeout_result(record):
                    timeout_streak.append(case["id"])
                    if len(timeout_streak) >= CONSECUTIVE_TIMEOUT_THRESHOLD and not streak_warned:
                        streak_warned = True
                        run.event(
                            "diagnostic_warning",
                            code="consecutive_timeouts",
                            severity="warning",
                            threshold=CONSECUTIVE_TIMEOUT_THRESHOLD,
                            count=len(timeout_streak),
                            cases=list(timeout_streak),
                            message=(
                                f"连续 {len(timeout_streak)} 个用例执行超时（{', '.join(timeout_streak)}），"
                                "请检查被测应用是否卡死、弹窗阻塞、桌面锁屏或 AX/权限异常"
                            ),
                        )
                else:
                    timeout_streak.clear()
                    streak_warned = False
                results.append(record)
                completed_cases += 1

            business = summarize_business_results(results)
            ui_suite = summarize_ui_suite_results(results)
            overall = overall_execution_status(business, ui_suite)
            run_warnings = _detect_consecutive_timeout_warnings(results)

            run.event(
                "business_summary",
                selected_metrics=selected_metrics,
                selected_cases=selected_case_ids,
                business=business,
            )
            if ui_suite is not None:
                run.event(
                    "ui_suite_summary",
                    selected_metrics=selected_metrics,
                    selected_cases=selected_case_ids,
                    ui_suite=ui_suite,
                )

            ui_metrics = None
            if (gold_snapshot_dir / "ui_checks.json").is_file():
                ui_metrics = summarize_v2_ui_metrics(
                    snapshot_gold,
                    {
                        "candidate": run.manifest["candidate"],
                        "selected_metrics": selected_metrics,
                        "selected_cases": selected_case_ids,
                        "results": results,
                        "ui_captures": all_ui_captures,
                    },
                    artifacts_dir=run.path,
                )
                run.event(
                    "ui_metrics_summary",
                    schema_version=ui_metrics["schema_version"],
                    formula=ui_metrics["formula"],
                    metrics=ui_metrics["metrics"],
                    checkpoint_count=len(ui_metrics["checkpoints"]),
                    selected_metrics=selected_metrics,
                    selected_cases=selected_case_ids,
                    ui_metrics_sha256=digest(ui_metrics),
                )

            harness_run = {
                "schema_version": SCHEMA_VERSION,
                "format": FORMAT,
                "run_id": run.manifest["run_id"],
                "mode": mode,
                "candidate": run.manifest["candidate"],
                "candidate_source": candidate_source,
                "candidate_relation": candidate_relation,
                "gold": snapshot_gold.summary(),
                "gold_files": gold_files,
                "selected_metrics": selected_metrics,
                "selected_cases": selected_case_ids,
                "tests_root": resolved_tests_root,
                "tests_root_sha256": tests_root_sha256,
                "pytest_args": normalized_pytest_args,
                "inspect_draft": bool(inspect_draft),
                "allow_validated": bool(allow_validated),
                "results": results,
                "metrics": business["metrics"],
                "business": business,
                "warnings": run_warnings,
                "ui_captures": all_ui_captures,
                "ui_metrics": ui_metrics,
            }
            if ui_suite is not None:
                harness_run["ui_suite"] = ui_suite
                harness_run["overall_status"] = overall
            write_json(run.path / "harness_run.json", harness_run)
            run.manifest["state"] = "tested"
            run.manifest["ended_at"] = now()
            run.manifest["metrics"] = overall
            run.save()
        except BaseException:
            if completed_cases == 0:
                shutil.rmtree(run.path, ignore_errors=True)
            else:
                run.manifest["state"] = "testing_interrupted"
                run.manifest["ended_at"] = now()
                run.save()
            raise

        if results_file is not None:
            dest = Path(results_file).expanduser().resolve()
            write_json(dest, harness_run)

        report_info = generate_report(run)

    return run, harness_run, report_info


def validate(
    project,
    metric,
    reference_b_path,
    *,
    cache_dir=None,
    original_a=None,
    project_binding=None,
    brand_tokens=None,
) -> dict:
    """Validate one metric catalog against reference_b in a temp work dir; keep only passing evidence."""
    project_dir = Path(project).expanduser().resolve()
    path = project_dir / "benchmark_gold"
    gold = MetricGold(path)
    require(metric in gold.catalogs, f"尚未生成指标：{metric}")
    require(
        gold.manifest["metrics"][metric]["status"] != "frozen",
        "冻结指标不可改写验证记录，请先生成新版本",
    )
    if metric == "F2":
        validate_catalogs(gold.catalogs, minimums=gold.minimums, bind_f1=True)

    identity = macos.app_identity(reference_b_path)
    existing_ref_b = gold.manifest.get("reference_b")
    other_validated_or_frozen = any(
        m != metric and meta.get("status") in {"validated", "frozen"}
        for m, meta in gold.manifest.get("metrics", {}).items()
    )
    has_binding = bool(gold.manifest.get("project_binding") or project_binding)
    if isinstance(existing_ref_b, dict) and existing_ref_b.get("app_sha256") and (
        other_validated_or_frozen or has_binding
    ):
        require(
            identity["app_sha256"] == existing_ref_b["app_sha256"]
            and identity["bundle_id"] == existing_ref_b["bundle_id"],
            "reference_b 的 app_sha256 或 bundle_id 与其他已验证指标或项目绑定不一致",
        )

    is_ui = is_ui_suite_metric(metric)
    evidence_subdir = metric_evidence_subdir(metric)
    work_root = project_dir / "replica/work/gold-validation"
    report_data = run_cases(
        gold,
        reference_b_path,
        work_root,
        metrics=[metric],
        cache_dir=cache_dir,
        capture_ui_ref=is_ui,
    )
    MetricGold(path)  # Test execution must not modify the Gold definitions or source files.

    successful = bool(report_data["results"]) and all(
        r.get("status") == "passed"
        and r.get("pytest_exit_code") == 0
        and not r.get("execution_errors")
        for r in report_data["results"]
    )
    validation_file = path / f"validation/{metric}.json"
    evidence_metric_dir = path / "evidence" / evidence_subdir
    manifest = copy.deepcopy(gold.manifest)

    if not successful:
        # Never copy failed validation logs into benchmark_gold/; prune stale passing records.
        if validation_file.exists():
            validation_file.unlink()
        if evidence_metric_dir.exists():
            shutil.rmtree(evidence_metric_dir)
        manifest["metrics"][metric]["status"] = "draft"
        seal(path, manifest)
        return {"status": "failed", **report_data}

    # Decision 1A: only `validate(metric="UI")` harvests `ui_captures` into `ui_checks.json`.
    # Validate all captured UI checkpoints BEFORE mutating benchmark_gold/ (atomic commit).
    ui_checks_entries = []
    if is_ui:
        for res in report_data["results"]:
            case_id = str(res.get("case_id") or "")
            case_caps = res.get("ui_captures")
            require(
                isinstance(case_caps, dict) and bool(case_caps),
                f"UI 套件用例 {case_id} 验证通过但未通过 capture_ui_checkpoint(...) 采集任何 UI 检查点",
            )
            for cid, cap in case_caps.items():
                require(isinstance(cap, dict), f"UI 检查点 {cid} 采集结果格式无效")
                cap_status = cap.get("capture_status", "ok")
                require(
                    cap_status == "ok",
                    f"UI 检查点 {cid} 采集状态异常（capture_status={cap_status!r}），禁止写入 Gold 真值",
                )
        captured_ui = report_data.get("ui_captures") or {}
        require(
            isinstance(captured_ui, dict) and bool(captured_ui),
            "UI 套件验证须至少采集 1 个 capture_status='ok' 的 UI 检查点",
        )
        for cid, cap in captured_ui.items():
            require(isinstance(cap, dict), f"UI 检查点 {cid} 采集结果格式无效")
            cap_status = cap.get("capture_status", "ok")
            require(
                cap_status == "ok",
                f"UI 检查点 {cid} 采集状态异常（capture_status={cap_status!r}），禁止写入 Gold 真值",
            )
            cap_metric = cap.get("metric")
            if cap_metric is not None:
                require(
                    cap_metric == UI_SUITE_METRIC,
                    f"UI 检查点 {cid} metric 须为 {UI_SUITE_METRIC!r}，实际为 {cap_metric!r}",
                )
            entry = {
                "id": cid,
                "case_id": cap.get("case_id"),
                "metric": UI_SUITE_METRIC,
                "label": cap.get("label") or "",
            }
            if cap.get("ax") is not None:
                entry["ax"] = cap["ax"]
            if cap.get("before_ax") is not None:
                entry["before_ax"] = cap["before_ax"]
            if cap.get("images"):
                entry["screenshots"] = cap["images"]
            raw_change_reason = cap.get("state_change_reason")
            clean_change_reason = (
                raw_change_reason.strip()
                if isinstance(raw_change_reason, str) and raw_change_reason.strip()
                else None
            )
            has_u1_evidence = (
                cap.get("response_ms") is not None
                or cap.get("before_ax") is not None
                or isinstance(cap.get("state_changed"), bool)
                or clean_change_reason is not None
            )
            if cap.get("window_ms") is not None and has_u1_evidence:
                entry["window_ms"] = cap["window_ms"]
            if cap.get("response_ms") is not None:
                entry["observed_response_ms"] = cap["response_ms"]
            if isinstance(cap.get("state_changed"), bool):
                entry["state_changed"] = cap["state_changed"]
            if clean_change_reason is not None:
                entry["state_change_reason"] = clean_change_reason
            ui_checks_entries.append(entry)

    update_params = inspect.signature(update_ui_checks).parameters
    supports_capture_source = "capture_source" in update_params
    should_update_ui = is_ui and bool(ui_checks_entries)

    backup_root = work_root / f".validate-backup-{uuid.uuid4().hex}"
    backup_root.mkdir(parents=True, exist_ok=True)
    tracked_files = (
        ("manifest.json", path / "manifest.json"),
        ("ui_checks.json", path / "ui_checks.json"),
        (f"validation_{metric}.json", validation_file),
    )
    tracked_dirs = (
        ("evidence_ui", path / "evidence/ui"),
        (f"evidence_{evidence_subdir}", evidence_metric_dir),
    )
    existed_files: dict[str, bool] = {}
    existed_dirs: dict[str, bool] = {}
    for key, src in tracked_files:
        existed_files[key] = src.is_file()
        if existed_files[key]:
            shutil.copy2(src, backup_root / key)
    for key, src in tracked_dirs:
        existed_dirs[key] = src.is_dir()
        if existed_dirs[key]:
            shutil.copytree(src, backup_root / key)

    try:
        # Path 1: extract/validate UI checks FIRST so any failure never leaves metric sealed as validated.
        if should_update_ui:
            update_kwargs = {
                "metric_scope": metric,
                "reference_b": identity,
                "original_a": original_a,
                "project_binding": project_binding,
                "brand_tokens": brand_tokens,
            }
            if supports_capture_source:
                update_kwargs["capture_source"] = "auto_capture"
            update_ui_checks(
                project_dir,
                {"checks": ui_checks_entries},
                **update_kwargs,
            )

        post_ui_gold = MetricGold(path)
        manifest = copy.deepcopy(post_ui_gold.manifest)

        # Prune prior evidence for this metric before writing deterministic passing logs.
        # On macOS APFS, `evidence/UI_suite` never collides with `evidence/ui`.
        if evidence_metric_dir.exists():
            shutil.rmtree(evidence_metric_dir)

        archived_results: list[dict] = []
        archived_ui_captures: dict[str, dict] = {}
        for result in report_data["results"]:
            artifacts = {}
            for filename in ("pytest.log", "command.json", "result.json", "toolkit-results.json"):
                source = Path(report_data["output"]) / result["case_id"] / filename
                if source.is_file():
                    relative = f"evidence/{evidence_subdir}/{result['case_id']}/{filename}"
                    destination = path / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if filename == "command.json":
                        sanitized_cmd = _sanitize_archived_command(
                            read_json(source), metric=metric, gold_path=path
                        )
                        write_json(destination, sanitized_cmd)
                    elif filename == "result.json":
                        sanitized_res = _sanitize_archived_result(
                            read_json(source), metric=metric, gold_ui=post_ui_gold.ui, gold_path=path
                        )
                        write_json(destination, sanitized_res)
                    else:
                        shutil.copy2(source, destination)
                    artifacts[filename] = {"path": relative, "sha256": sha256(destination)}
            result["artifacts"] = artifacts
            sanitized_entry = _sanitize_archived_result(
                result, metric=metric, gold_ui=post_ui_gold.ui, gold_path=path
            )
            sanitized_entry["artifacts"] = copy.deepcopy(artifacts)
            archived_results.append(sanitized_entry)
            if is_ui:
                for cid, cap in (sanitized_entry.get("ui_captures") or {}).items():
                    if isinstance(cap, dict):
                        archived_ui_captures[str(cid)] = cap

        if is_ui:
            for cid, cap in (report_data.get("ui_captures") or {}).items():
                cid_str = str(cid)
                if cid_str not in archived_ui_captures and isinstance(cap, dict):
                    archived_ui_captures[cid_str] = _sanitize_archived_ui_capture(
                        cid_str, cap, gold_ui=post_ui_gold.ui, gold_path=path
                    )

        meta = post_ui_gold.manifest["metrics"][metric]
        candidate_label = Path(report_data["candidate"]).name if isinstance(report_data.get("candidate"), str) else report_data.get("candidate")
        record = {
            **report_data,
            "candidate": candidate_label,
            "output": f"evidence/{evidence_subdir}",
            "results": archived_results,
            "ui_captures": archived_ui_captures,
            "definition_sha256": meta["definition_sha256"],
            "suite_files": meta["suite_files"],
            "reference": _sanitize_archived_reference(identity),
            "validated_at": now(),
        }
        if metric == "F2":
            record["f1_dependencies_sha256"] = f1_dependencies_sha256(post_ui_gold.catalogs)
            record["f1_definition_sha256"] = post_ui_gold.manifest["metrics"]["F1"]["definition_sha256"]
        write_json(validation_file, record)

        manifest["metrics"][metric]["status"] = "validated"
        manifest["reference_b"] = identity
        if original_a is not None:
            manifest["original_a"] = copy.deepcopy(original_a)
        if project_binding is not None:
            manifest["project_binding"] = copy.deepcopy(project_binding)
        manifest["brand_tokens"] = _merge_brand_tokens(
            manifest.get("brand_tokens"),
            brand_tokens,
            identity,
        )
        seal(path, manifest)

        refreshed = MetricGold(path)
        refreshed.validation(metric)
    except BaseException:
        for key, dst in tracked_dirs:
            if dst.exists():
                shutil.rmtree(dst)
            if existed_dirs[key]:
                shutil.copytree(backup_root / key, dst)
        for key, dst in tracked_files:
            if existed_files[key]:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_root / key, dst)
            elif dst.exists():
                dst.unlink()
        raise
    finally:
        shutil.rmtree(backup_root, ignore_errors=True)

    return {
        "status": "validated",
        **report_data,
        "ui_checks": refreshed.manifest.get("ui_checks"),
    }
