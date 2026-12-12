"""Original Skill Gold producer, adapted only for a locked existing B.

Metric generation, UI collection, validation, freezing and export reuse the original
implementation. Existing-B readiness replaces replication phases and A/B parity;
all executable test targets remain B.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import inspect
import json
import plistlib
import re
import subprocess
import sys
from pathlib import Path

import readiness
from b_reference import assert_gold_binding, context
from benchmark_harness import macos as harness_macos
from benchmark_harness.core import lock, read_json, relative_file, require
from benchmark_harness.metric_gold import (
    ALL_CATALOG_METRICS,
    BUSINESS_METRIC_NAMES,
    DATA_INTERFACES_FILENAME,
    DEFAULT_MINIMUMS,
    DEFAULT_UI_MINIMUM,
    FORMAT,
    METRIC_NAMES,
    MINIMUM_SAFETY_FLOORS,
    MINIMUMS,
    SCHEMA_VERSION,
    UI_MINIMUM_SAFETY_FLOOR,
    UI_SUITE_EVIDENCE_SUBDIR,
    UI_SUITE_METRIC,
    MetricGold,
    _check_owner_metric,
    export as _export_gold,
    freeze as _freeze_gold,
    generate as _generate_gold,
    is_ui_suite_metric,
    metric_evidence_subdir,
    reset_reference as _reset_reference_gold,
    update_ui_checks as _update_ui_checks_gold,
)
from benchmark_harness.metric_runner import run_cases, validate as _validate_gold
from common import file_digest_cache, nonempty

LOCK_RELPATH = ".ax-skill/authoring.lock"

__all__ = [
    "ALL_CATALOG_METRICS",
    "BUSINESS_METRIC_NAMES",
    "DEFAULT_MINIMUMS",
    "DEFAULT_UI_MINIMUM",
    "FORMAT",
    "GOLD_SCHEMAS",
    "LOCK_RELPATH",
    "METRIC_NAMES",
    "MINIMUMS",
    "SCHEMA_VERSION",
    "UI_MINIMUM_SAFETY_FLOOR",
    "UI_SUITE_EVIDENCE_SUBDIR",
    "UI_SUITE_METRIC",
    "check",
    "delivery_gate",
    "errors",
    "export",
    "freeze",
    "generate",
    "is_ui_suite_metric",
    "local",
    "main",
    "metric_evidence_subdir",
    "plan",
    "project_binding",
    "reset_reference",
    "resolve_reference_b",
    "root",
    "summary",
    "update_ui_checks",
    "validate",
]


def root(project) -> Path:
    return Path(project).expanduser().resolve() / "benchmark_gold"


def local(directory, value) -> Path:
    require(nonempty(value), "Gold 引用须为包内相对路径")
    return relative_file(directory, value)


def _project_root(project) -> Path:
    return Path(project).expanduser().resolve()


def _is_bound_project(project) -> bool:
    readiness.config(project)
    return True


@contextlib.contextmanager
def _locked(project):
    project_path = readiness.project_root(project)
    readiness.config(project_path)
    with lock(project_path / ".ax-skill/authoring.lock"):
        yield


def project_binding(project) -> dict:
    return readiness.binding(project)


def delivery_gate(project, *, require_delivered: bool = False) -> None:
    """Use existing-B readiness instead of original replication/delivered phases."""
    readiness.binding(project)


def _original_a_provenance(project) -> None:
    return None


def _extract_identity_tokens(entry: dict | None) -> list[str]:
    tokens: list[str] = []
    if not isinstance(entry, dict):
        return tokens
    for field in ("name", "display_name", "bundle_name", "bundle_id"):
        value = entry.get(field)
        if isinstance(value, str) and value.strip():
            tokens.append(value.strip())
    for path_key in ("path", "app_path"):
        raw = entry.get(path_key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        bundle = Path(raw).expanduser()
        if bundle.suffix == ".app" and bundle.stem:
            tokens.append(bundle.stem)
        plist_path = bundle / "Contents/Info.plist"
        if bundle.is_dir() and plist_path.is_file():
            try:
                with plist_path.open("rb") as handle:
                    info = plistlib.load(handle)
            except (OSError, ValueError, plistlib.InvalidFileException):
                info = None
            if isinstance(info, dict):
                for plist_key in ("CFBundleDisplayName", "CFBundleName", "CFBundleIdentifier"):
                    value = info.get(plist_key)
                    if isinstance(value, str) and value.strip():
                        tokens.append(value.strip())
    return tokens


def _derive_brand_tokens(reference_b: dict | None = None, *, project=None, extra=None) -> list[str]:
    tokens: list[str] = []
    for item in extra or ():
        if isinstance(item, str) and item.strip():
            tokens.append(item.strip())
    tokens.extend(_extract_identity_tokens(reference_b))
    if project is not None:
        tokens.extend(_extract_identity_tokens({"path": readiness.config(project)["reference"]}))
    unique = list(dict.fromkeys(tokens))
    unique.sort(key=len, reverse=True)
    return unique


def _resolve_reference_b_with_identity(project, explicit=None, gold=None) -> tuple[Path, dict]:
    _, identity = context(project)
    reference = Path(identity["path"]).resolve()
    if explicit is not None:
        require(Path(explicit).expanduser().resolve() == reference,
                "--reference 须指向项目锁定 B，不允许更换被测应用")
    return reference, identity


def resolve_reference_b(project, explicit=None, gold=None) -> Path:
    """Resolve only the project's verified and locked existing B."""
    reference, _ = _resolve_reference_b_with_identity(project, explicit=explicit, gold=gold)
    return reference


def _verify_identity_matches(recorded: dict | None, actual: dict, label: str) -> None:
    require(
        isinstance(recorded, dict) and nonempty(recorded.get("app_sha256")),
        f"Gold manifest 缺少 {label} 身份记录",
    )
    require(
        recorded.get("app_sha256") == actual.get("app_sha256")
        and recorded.get("bundle_id") == actual.get("bundle_id"),
        f"当前 B 构建与 Gold 记录的 {label} 身份或哈希不一致",
    )


def _check_existing_cross_metric_binding(
    directory: Path,
    *,
    metric: str | None,
    binding: dict,
    ref_b_identity: dict,
    require_match_even_if_draft: bool = False,
) -> None:
    if not (directory / "manifest.json").is_file():
        return
    existing = MetricGold(directory)
    existing_binding = existing.manifest.get("project_binding")
    existing_ref = existing.manifest.get("reference_b")
    other_locked = any(
        name != metric and meta.get("status") in {"validated", "frozen"}
        for name, meta in (existing.manifest.get("metrics") or {}).items()
    )
    if require_match_even_if_draft:
        if existing_binding is not None:
            require(
                existing_binding == binding,
                "B 构建、源码或开发记录已偏离 Gold project_binding；请先执行 benchmark_gold.py reset-reference 后重新生成并验证",
            )
        if existing_ref is not None:
            _verify_identity_matches(existing_ref, ref_b_identity, "reference_b")
    elif other_locked:
        if existing_binding is not None:
            require(
                existing_binding == binding,
                "B 构建、源码或开发记录已偏离其他已验证/冻结指标的 project_binding；"
                "如需切换至新版 B，请先执行 benchmark_gold.py reset-reference 重绑并重验",
            )
        if existing_ref is not None:
            _verify_identity_matches(existing_ref, ref_b_identity, "reference_b")


def _prepare_context(project, *, explicit_reference=None, metric=None, require_binding_match=False):
    binding, identity = context(project)
    reference = Path(identity["path"])
    if isinstance(explicit_reference, (str, Path)):
        require(Path(explicit_reference).expanduser().resolve() == reference,
                "--reference 须指向项目锁定 B，不允许更换被测应用")
    elif isinstance(explicit_reference, dict):
        _verify_identity_matches(explicit_reference, identity, "reference_b")
    _check_existing_cross_metric_binding(
        root(project), metric=metric, binding=binding, ref_b_identity=identity,
        require_match_even_if_draft=True,
    )
    return reference, identity, None, binding, _derive_brand_tokens(identity, project=project)


def _enrich_summary(gold: MetricGold, *, files_verified: bool = True) -> dict:
    data = dict(gold.summary())
    manifest = gold.manifest
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("format", FORMAT)
    data.setdefault("gold_id", manifest.get("gold_id"))
    data.setdefault("version", manifest.get("version"))
    data.setdefault("status", manifest.get("status"))
    data.setdefault("path", str(gold.path))
    data.setdefault("minimums", copy.deepcopy(gold.minimums))
    data.setdefault("minimums_reason", gold.minimums_reason)
    data.setdefault("minimums_per_metric_reasons", copy.deepcopy(gold.minimums_per_metric_reasons))
    data.setdefault("gui_coverage_reason", gold.gui_coverage_reason)
    data.setdefault("ui_coverage_reason", gold.ui_coverage_reason)
    data.setdefault("execution_coverage", copy.deepcopy(gold.execution_coverage))
    data.setdefault("ui_checks", copy.deepcopy(manifest.get("ui_checks")))
    data.setdefault("data_interfaces", copy.deepcopy(manifest.get("data_interfaces")))
    data.setdefault("reference_b", copy.deepcopy(manifest.get("reference_b")))
    data.setdefault("original_a", copy.deepcopy(manifest.get("original_a")))
    data["files_verified"] = files_verified
    if isinstance(manifest.get("project_binding"), dict):
        data.setdefault(
            "project_binding",
            {
                "schema_version": manifest["project_binding"].get("schema_version"),
                "mode": manifest["project_binding"].get("mode"),
                "fingerprints": copy.deepcopy(manifest["project_binding"].get("fingerprints")),
            },
        )
    return data


def summary(project) -> dict:
    directory = root(project)
    manifest_path = directory / "manifest.json"
    if not manifest_path.exists():
        return {
            "status": "not_created",
            "schema_version": SCHEMA_VERSION,
            "format": FORMAT,
            "path": str(directory),
            "minimums": dict(DEFAULT_MINIMUMS),
            "ui_coverage_reason": None,
            "ui_suite": {
                "status": "not_configured",
                "configured": False,
                "case_count": 0,
                "minimum": None,
                "required_for_gui": False,
                "ui_coverage_reason": None,
            },
            "metrics": {
                m: {"count": 0, "minimum": minimum, "missing": minimum, "status": "not_generated"}
                for m, minimum in DEFAULT_MINIMUMS.items()
            },
        }
    try:
        raw_manifest = read_json(manifest_path)
        if not isinstance(raw_manifest, dict) or raw_manifest.get("schema_version") != SCHEMA_VERSION:
            schema_ver = raw_manifest.get("schema_version") if isinstance(raw_manifest, dict) else None
            return {
                "status": "invalid",
                "schema_version": schema_ver,
                "format": "legacy-episodes" if schema_ver == 1 else "unknown",
                "path": str(directory),
                "gold_id": raw_manifest.get("gold_id") if isinstance(raw_manifest, dict) else None,
                "version": raw_manifest.get("version") if isinstance(raw_manifest, dict) else None,
                "minimums": dict(DEFAULT_MINIMUMS),
                "metrics": {},
                "files_verified": False,
                "error": f"不支持的 Gold schema_version={schema_ver}；仅支持 v2 metric-cases",
            }
        return _enrich_summary(MetricGold(directory), files_verified=True)
    except (OSError, ValueError, KeyError, TypeError, re.error) as error:
        return {
            "status": "invalid",
            "schema_version": SCHEMA_VERSION,
            "format": FORMAT,
            "path": str(directory),
            "minimums": dict(DEFAULT_MINIMUMS),
            "metrics": {},
            "files_verified": False,
            "error": str(error),
        }


def check(project, *, metric=None) -> dict:
    directory = root(project)
    gold = MetricGold(directory)
    metrics_meta = gold.manifest.get("metrics") or {}
    if metric is not None:
        selected = [metric] if isinstance(metric, str) else list(dict.fromkeys(metric))
        require(bool(selected), "核验至少需要指定一个指标")
        for name in selected:
            require(name in ALL_CATALOG_METRICS, f"未知指标：{name}")
            require(name in gold.catalogs, f"尚未生成指标：{name}")
            status = (metrics_meta.get(name) or {}).get("status")
            if status == "frozen":
                gold.require_formal([name])
            elif status == "validated":
                gold.validation(name)
    else:
        for name, meta in metrics_meta.items():
            status = meta.get("status") if isinstance(meta, dict) else None
            if status == "frozen":
                gold.require_formal([name])
            elif status == "validated":
                gold.validation(name)
        if gold.manifest.get("status") == "frozen":
            gold.require_formal()

    bound, identity = context(project)
    assert_gold_binding(gold, bound, identity)
    return _enrich_summary(gold, files_verified=True)


def errors(project) -> list[str]:
    if not (root(project) / "manifest.json").exists():
        return []
    try:
        check(project)
        return []
    except (OSError, ValueError, KeyError, TypeError, re.error, subprocess.SubprocessError) as error:
        return ["Benchmark Gold：" + str(error)]


def plan(project, metric=None, *, reference=None) -> dict:
    require(metric is None or metric in ALL_CATALOG_METRICS, f"未知指标：{metric}")
    project_path = _project_root(project)
    ref_b_identity = None
    orig_a = None
    binding = None
    if _is_bound_project(project_path):
        delivery_gate(project_path)
        binding = project_binding(project_path)
        _, ref_b_identity = _resolve_reference_b_with_identity(project_path, explicit=reference)
        orig_a = _original_a_provenance(project_path)
    elif reference is not None:
        ref_b_path = resolve_reference_b(project_path, explicit=reference)
        ref_b_identity = harness_macos.app_identity(ref_b_path)

    current = summary(project_path)
    raw_minimums = current.get("minimums")
    minimums = (
        dict(raw_minimums)
        if isinstance(raw_minimums, dict)
        and set(BUSINESS_METRIC_NAMES) <= set(raw_minimums) <= set(ALL_CATALOG_METRICS)
        else dict(DEFAULT_MINIMUMS)
    )
    ui_present = UI_SUITE_METRIC in (current.get("metrics") or {}) or UI_SUITE_METRIC in minimums
    if metric is not None:
        selected = [metric]
    elif ui_present:
        selected = list(ALL_CATALOG_METRICS)
    else:
        selected = list(BUSINESS_METRIC_NAMES)
    artifact_candidates = (
        project_path / DATA_INTERFACES_FILENAME,
        project_path / ".ax-skill/project.json",
        project_path / "testability/inventory.json",
        project_path / "testability/verification.json",
        project_path / "contracts/ax-contract.json",
        project_path / "public-contract.md",
    )
    hints = [str(p) for p in artifact_candidates if p.exists()]
    metrics_plan = {}
    for name in selected:
        meta = (current.get("metrics") or {}).get(name) or {}
        count = int(meta.get("count", 0))
        default_min = DEFAULT_UI_MINIMUM if name == UI_SUITE_METRIC else DEFAULT_MINIMUMS[name]
        minimum = int(minimums.get(name, default_min))
        metrics_plan[name] = {
            "minimum": minimum,
            "count": count,
            "missing": max(0, minimum - count),
            "status": meta.get("status", "not_generated"),
        }
    result = {
        "status": "planned",
        "schema_version": SCHEMA_VERSION,
        "format": FORMAT,
        "gold_status": current.get("status", "not_created"),
        "minimums": minimums,
        "default_minimums": dict(DEFAULT_MINIMUMS),
        "minimum_safety_floors": dict(MINIMUM_SAFETY_FLOORS),
        "default_ui_minimum": DEFAULT_UI_MINIMUM,
        "ui_minimum_safety_floor": UI_MINIMUM_SAFETY_FLOOR,
        "metrics": metrics_plan,
        "execution_coverage": current.get("execution_coverage"),
        "ui_suite": current.get("ui_suite"),
        "ui_coverage_reason": current.get("ui_coverage_reason"),
        "ui_checks": current.get("ui_checks"),
        "data_interfaces": current.get("data_interfaces"),
        "optional_reference_material": hints,
        "guidance": (
            "分别编写五套独立不重复的业务 metric-cases 用例（F1/F2/D1/D3/D4，禁止调用 capture_ui_checkpoint），"
            "并在 GUI 应用下独立编写 UI 套件（--metric UI，默认最低 10 条、安全下限 3 条，须调用 capture_ui_checkpoint "
            "以在已验收参考版 B 上采集 S1/U1/U2 界面基线；若应用确无需 UI 套件须声明 ui_coverage_reason）。"
            "B 的能力与契约资料仅供参考。F2 须在同一 GUI 实例连续组合至少两个不同 F1 功能；"
            "F1 须覆盖真实 GUI 交互，并遵守 data-interfaces.json 公开数据接口契约。"
        ),
    }
    if ref_b_identity is not None:
        result["reference_b"] = ref_b_identity
    if orig_a is not None:
        result["original_a"] = orig_a
    if binding is not None:
        result["project_binding"] = binding
    return result


def generate(
    project,
    metric,
    document,
    *,
    reference_b=None,
    original_a=None,
    project_binding=None,
    brand_tokens=None,
) -> dict:
    _, ref_b_identity, orig_a, binding, derived_tokens = _prepare_context(
        project,
        explicit_reference=reference_b,
        metric=metric,
        require_binding_match=False,
    )
    if _is_bound_project(project):
        if project_binding is not None:
            require(project_binding == binding, "显式传入的 project_binding 与当前 B 锁版状态不一致")
        effective_orig_a = original_a if original_a is not None else orig_a
        effective_tokens = _derive_brand_tokens(ref_b_identity, project=project, extra=brand_tokens)
    else:
        binding = project_binding
        effective_orig_a = original_a
        effective_tokens = (
            _derive_brand_tokens(ref_b_identity, extra=brand_tokens)
            if ref_b_identity is not None
            else _derive_brand_tokens(extra=[*(derived_tokens or ()), *(brand_tokens or ())])
            if (derived_tokens or brand_tokens)
            else None
        )
    return _generate_gold(
        project,
        metric,
        document,
        reference_b=ref_b_identity,
        original_a=effective_orig_a,
        project_binding=binding,
        brand_tokens=effective_tokens,
    )


def update_ui_checks(
    project,
    document,
    *,
    metric_scope=None,
    reference_b=None,
    original_a=None,
    project_binding=None,
    brand_tokens=None,
    merge=None,
    capture_source=None,
) -> dict:
    _, ref_b_identity, orig_a, binding, derived_tokens = _prepare_context(
        project,
        explicit_reference=reference_b,
        metric=metric_scope,
        require_binding_match=True,
    )
    if _is_bound_project(project):
        if project_binding is not None:
            require(project_binding == binding, "显式传入的 project_binding 与当前 B 锁版状态不一致")
        effective_orig_a = original_a if original_a is not None else orig_a
        effective_tokens = _derive_brand_tokens(ref_b_identity, project=project, extra=brand_tokens)
    else:
        binding = project_binding
        effective_orig_a = original_a
        effective_tokens = (
            _derive_brand_tokens(ref_b_identity, extra=brand_tokens)
            if ref_b_identity is not None
            else _derive_brand_tokens(extra=[*(derived_tokens or ()), *(brand_tokens or ())])
            if (derived_tokens or brand_tokens)
            else None
        )
    kwargs = {
        "metric_scope": metric_scope,
        "reference_b": ref_b_identity,
        "original_a": effective_orig_a,
        "project_binding": binding,
    }
    params = inspect.signature(_update_ui_checks_gold).parameters
    has_var_kw = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values())
    if "brand_tokens" in params or has_var_kw:
        kwargs["brand_tokens"] = effective_tokens
    if merge is not None and ("merge" in params or has_var_kw):
        kwargs["merge"] = merge
    if capture_source is not None and ("capture_source" in params or has_var_kw):
        kwargs["capture_source"] = capture_source
    return _update_ui_checks_gold(project, document, **kwargs)


def validate(project, metric, reference=None, *, cache_dir=None) -> dict:
    if _is_bound_project(project):
        ref_b_path, ref_b_identity, orig_a, binding, tokens = _prepare_context(
            project,
            explicit_reference=reference,
            metric=metric,
            require_binding_match=True,
        )
    else:
        directory = root(project)
        existing = MetricGold(directory) if (directory / "manifest.json").is_file() else None
        ref_b_path = resolve_reference_b(project, explicit=reference, gold=existing)
        ref_b_identity = None
        orig_a = None
        binding = None
        tokens = _derive_brand_tokens({"path": str(ref_b_path)})
    result = _validate_gold(
        project,
        metric,
        ref_b_path,
        cache_dir=cache_dir,
        original_a=orig_a,
        project_binding=binding,
        brand_tokens=tokens,
    )
    if result.get("status") == "validated" and not result.get("ui_captures"):
        gold_dir = root(project)
        ui_path = gold_dir / "ui_checks.json"
        if ui_path.is_file():
            existing_ui = read_json(ui_path)
            case_to_metric: dict[str, str] = {}
            if (gold_dir / "manifest.json").is_file():
                try:
                    loaded_gold = MetricGold(gold_dir)
                    case_to_metric = {
                        case["id"]: m
                        for m, cat in loaded_gold.catalogs.items()
                        for case in cat["cases"]
                    }
                except (OSError, ValueError, KeyError, TypeError):
                    case_to_metric = {}
            has_stale_auto = any(
                isinstance(c, dict)
                and _check_owner_metric(c, case_to_metric) == metric
                and c.get("source") == "auto_capture"
                for c in (existing_ui.get("checks") or [])
            )
            if has_stale_auto:
                refreshed = _update_ui_checks_gold(
                    project,
                    {"checks": []},
                    metric_scope=metric,
                    reference_b=ref_b_identity,
                    original_a=orig_a,
                    project_binding=binding,
                    brand_tokens=tokens,
                    capture_source="auto_capture",
                )
                result["ui_checks"] = refreshed.get("ui_checks")
    gold_dir = root(project)
    if (gold_dir / "manifest.json").is_file():
        try:
            post_summary = MetricGold(gold_dir).summary()
            result["execution_coverage"] = post_summary.get("execution_coverage")
            result["ui_suite"] = post_summary.get("ui_suite")
        except (OSError, ValueError, KeyError, TypeError):
            pass
    readiness.binding(project)
    return result


def freeze(project, metric=None) -> dict:
    require_di = False
    if _is_bound_project(project):
        delivery_gate(project, require_delivered=True)
        gold = MetricGold(root(project))
        binding = project_binding(project)
        require(
            gold.manifest.get("project_binding") == binding,
            "B 构建、源码或开发记录已偏离 Gold project_binding；请重新生成并验证后再冻结",
        )
        _, ref_b_identity = _resolve_reference_b_with_identity(project, gold=gold)
        _verify_identity_matches(gold.manifest.get("reference_b"), ref_b_identity, "reference_b")
        require_di = True
    return _freeze_gold(project, metric, require_data_interfaces=require_di)


def export(project, destination) -> dict:
    require_di = False
    if _is_bound_project(project):
        delivery_gate(project, require_delivered=True)
        gold = MetricGold(root(project), formal=True)
        binding = project_binding(project)
        require(
            gold.manifest.get("project_binding") == binding,
            "B 构建、源码或开发记录已偏离 Gold project_binding；请重新生成并验证后再导出",
        )
        _, ref_b_identity = _resolve_reference_b_with_identity(project, gold=gold)
        _verify_identity_matches(gold.manifest.get("reference_b"), ref_b_identity, "reference_b")
        require_di = True
    return _export_gold(project, destination, require_data_interfaces=require_di)


def reset_reference(project, reference=None, *, reason=None, archive: bool = True) -> dict:
    """Atomically downgrade all metrics to draft, clear stale validation/evidence, and rebind reference_b."""
    if _is_bound_project(project):
        binding = project_binding(project)
        _, ref_b_identity = _resolve_reference_b_with_identity(
            project,
            explicit=reference if isinstance(reference, (str, Path)) else None,
        )
        if isinstance(reference, dict):
            _verify_identity_matches(reference, ref_b_identity, "reference_b")
        orig_a = _original_a_provenance(project)
        tokens = _derive_brand_tokens(ref_b_identity, project=project)
        return _reset_reference_gold(
            project,
            reference_b=ref_b_identity,
            original_a=orig_a,
            project_binding=binding,
            brand_tokens=tokens,
            reason=reason,
            archive=archive,
        )

    if isinstance(reference, dict):
        ref_b_identity = reference
    else:
        directory = root(project)
        existing = MetricGold(directory) if (directory / "manifest.json").is_file() else None
        ref_b_path = resolve_reference_b(project, explicit=reference, gold=existing)
        ref_b_identity = harness_macos.app_identity(ref_b_path)
    tokens = _derive_brand_tokens(ref_b_identity)
    return _reset_reference_gold(
        project,
        reference_b=ref_b_identity,
        brand_tokens=tokens,
        reason=reason,
        archive=archive,
    )


def _infer_formal_metrics(gold: MetricGold, metrics, case_ids):
    if metrics:
        return list(dict.fromkeys(metrics))
    if case_ids:
        case_to_metric = {
            case["id"]: name
            for name, catalog in gold.catalogs.items()
            for case in catalog["cases"]
        }
        unknown = [cid for cid in case_ids if cid not in case_to_metric]
        require(not unknown, f"未知用例 ID：{', '.join(unknown)}")
        return list(dict.fromkeys(case_to_metric[cid] for cid in case_ids))
    return None


GENERATE_SCHEMA_HELP = (
    'document JSON 字段：\n'
    '{"gold_id"?: str, "version"?: str (默认 "v1"),\n'
    ' "minimums"?: {"F1": int, "F2": int, "D1": int, "D3": int, "D4": int, "UI"?: int},\n'
    ' "minimums_reason"?: str (偏离默认 250/80/150/150/40 或 UI<10 时必填具体理由，拒绝空泛占位词),\n'
    ' "minimums_per_metric_reasons"?: {metric: str} (多能力项目压缩至安全下限 10/5/10/10/5 以下、UI<3 或 D1/D3<75 时逐指标必填),\n'
    ' "gui_coverage_reason"?: str (F1 用例以 CLI/无头为主或 D1 低于 GUI 门槛时必填具体理由),\n'
    ' "ui_coverage_reason"?: str (GUI 应用整包冻结/导出豁免独立 UI 套件时必填具体理由),\n'
    ' "references"?: [任意参考说明],\n'
    ' "files": {"tests/test_feature.py": "project_relative_source.py", ...},\n'
    ' "cases": [{"id": str, "goal": str, "preconditions": [str],\n'
    '            "steps": [str], "checks": [{"claim": str, "expected": JSON值}],\n'
    '            "test": "tests/test_feature.py::test_name", "timeout"?: 正数, "references"?: [...]}]}\n'
    'F2: steps 改为 [{"f1_id": str, "action": str}, ...]，continuous 必须为 true 且须在真实 GUI 实例中运行。\n'
    '独立 UI 套件（--metric UI，写入 metrics/UI.json 与 suites/UI/）：每条 UI 用例必须调用 capture_ui_checkpoint(...)；\n'
    '业务指标（F1/F2/D1/D3/D4）生成时严格禁止调用 capture_ui_checkpoint(...)。\n'
    '静态测试卫生门禁：禁止 @parametrize、禁止 capture_ui_checkpoint(..., state_changed=True) 硬编码、\n'
    '禁止无轮询单次 assert ax.find(...)；项目存在 data-interfaces.json 时自动校验并锚定进 benchmark_gold/。\n'
    '默认最低数量 F1=250、F2=80、D1=150、D3=150、D4=40、可选 UI=10（安全下限 3）；未达标可保存草案，不能冻结。\n'
    '输出 JSON；现成 B 项目强制校验 readiness 锁版与 reference_b。'
)

UI_CHECKS_SCHEMA_HELP = (
    'document JSON 字段（v2 metric-ui-checks）：\n'
    '{"schema_version"?: 2, "format"?: "metric-ui-checks", "merge"?: bool,\n'
    ' "u2"?: {"formula_version": "v1.0-three-metrics",\n'
    '         "weights": {"ssim": 0.35, "lpips": 0.35, "psnr": 0.30},\n'
    '         "normalization": {"ssim": "clip(x,0,1)", "lpips": "exp(-x/0.5)", "psnr": "clip((x-15)/30,0,1)"}},\n'
    ' "checks": [{"id": str, "case_id"?: str|null, "metric"?: "F1|F2|D1|D3|D4|UI"|null, "label"?: str,\n'
    '             "s1"?: {"status": "applicable|not_applicable", "ax"?: "project_rel.ax.json", "assertions"?: [...]},\n'
    '             "u1"?: {"status": "applicable|not_applicable", "window_ms"?: 2000, "observed_response_ms"?: num, "before_ax"?: str, "state_changed"?: bool, "state_change_reason"?: str},\n'
    '             "u2"?: {"status": "applicable|not_applicable", "reference_images": ["project_rel.png", ...]}}]}\n'
    'CLI 默认按 check_id 合并（等价 --merge，不清空既有自动采证）；传 --replace 或 JSON "merge": false 可替换非冻结检查点；\n'
    '可配合 --metric（含 UI）限定单一指标范围，已冻结指标的检查点始终受保护不可覆盖或移除。\n'
    '输出 JSON；基于已验收参考版 B（reference_b）导入并封存 S1/U1/U2 界面基线。'
)

GOLD_SCHEMAS = {
    "generate": GENERATE_SCHEMA_HELP,
    "ui-checks": UI_CHECKS_SCHEMA_HELP,
}


def _build_parser() -> argparse.ArgumentParser:
    fmt = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        description=(
            "分指标 Benchmark Gold（v2 metric-cases）：以已验收参考版 B（reference_b）为真值，"
            "独立生成、验证、导入 S1/U1/U2 基线、冻结与导出；全部子命令输出 JSON。"
        ),
        formatter_class=fmt,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    command_help = {
        "plan": "查看 5 业务指标与独立 UI 套件缺口、B 契约/验证资料及锁版状态（输出 JSON）",
        "generate": "按指标（F1/F2/D1/D3/D4/UI）生成或更新独立用例目录与测试套件（输入与输出 JSON）",
        "ui-checks": "导入或合并已验收参考版 B 的 S1/U1/U2 UI 基线检查点（输入与输出 JSON）",
        "validate": "在已验收参考版 B 上实测验证单个指标（含 UI 套件）并封存通过日志与 UI 基线（输出 JSON）",
        "run": "仅在锁定 B 上使用原 pytest 执行器诊断或运行 Gold 用例（输出 JSON）",
        "freeze": "在 B 验证通过后可选冻结满足最低数量的指标或整包（含 UI 套件）（输出 JSON）",
        "export": "将全部冻结的 v2 Benchmark Gold（含已配置 UI 套件）导出为干净的 .zip 归档（输出 JSON）",
        "reset-reference": "原子归档旧状态、将全部指标降为 draft、清理旧验证/证据并重绑新版 reference_b（输出 JSON）",
        "check": "核验 v2 Gold 完整性、验证回执及 B 的 project_binding（输出 JSON）",
        "status": "查看当前 Benchmark Gold 状态摘要（含 UI 套件状态）（输出 JSON）",
    }
    for name in (
        "plan",
        "generate",
        "ui-checks",
        "validate",
        "run",
        "freeze",
        "export",
        "reset-reference",
        "check",
        "status",
    ):
        command = sub.add_parser(
            name,
            help=command_help[name],
            description=command_help[name],
            formatter_class=fmt,
            epilog=GOLD_SCHEMAS.get(name, "输出 JSON；v2 metric-cases 各指标独立生成、验证和冻结。"),
        )
        command.add_argument(
            "project",
            type=Path,
            help="现成 B 的工作目录（已登记 .ax-skill 配置并完成锁版）",
        )
        if name == "generate":
            command.add_argument("document", type=Path, help="该指标的用例与测试文件映射 JSON")
        if name == "ui-checks":
            command.add_argument("document", type=Path, help="v2 UI 基线（S1/U1/U2）导入 JSON")
            mode_group = command.add_mutually_exclusive_group()
            mode_group.add_argument(
                "--merge",
                action="store_true",
                help="按 check_id 合并到现有 ui_checks.json（默认行为，保留既有自动采证与其他检查点）",
            )
            mode_group.add_argument(
                "--replace",
                action="store_true",
                help="替换非冻结检查点（配合 --metric 时仅替换该指标非冻结检查点；已冻结指标始终保留）",
            )
        if name in {"plan", "generate", "ui-checks", "validate", "freeze"}:
            command.add_argument(
                "--metric",
                choices=ALL_CATALOG_METRICS,
                required=name in {"generate", "validate"},
                help="目标指标（F1/F2/D1/D3/D4/UI）",
            )
        if name == "check":
            command.add_argument(
                "--metric",
                action="append",
                choices=ALL_CATALOG_METRICS,
                help="仅核验所选指标（F1/F2/D1/D3/D4/UI），可重复；省略时核验全部已生成指标",
            )
        if name in {"plan", "generate", "ui-checks", "validate", "reset-reference"}:
            command.add_argument(
                "--reference",
                type=Path,
                help="项目锁定 B 的 .app 路径；省略时从 .ax-skill/project.json 读取，禁止切换其他应用",
            )
        if name == "validate":
            command.add_argument("--cache", type=Path, help="原生辅助程序缓存目录（可选）")
        if name == "reset-reference":
            command.add_argument("--reason", help="重绑 reference_b 的原因说明（写入审计记录）")
            command.add_argument(
                "--archive",
                action=argparse.BooleanOptionalAction,
                default=True,
                help="重置前将旧 manifest/validation/evidence 归档到 replica/gold-history/reference-reset/（默认启用；可用 --no-archive 跳过）",
            )
        if name == "run":
            command.add_argument(
                "--metric",
                action="append",
                choices=ALL_CATALOG_METRICS,
                help="只运行所选指标（F1/F2/D1/D3/D4/UI），可重复",
            )
            command.add_argument("--case", action="append", help="只运行所选独立用例 ID，可重复")
            command.add_argument("--inspect-draft", action="store_true", help="仅诊断草案，不计入正式通过")
            command.add_argument("--output", type=Path, help="运行输出目录（默认 <project>/replica/work/gold-runs）")
            command.add_argument("--cache", type=Path, help="原生辅助程序缓存目录（可选）")
        if name == "export":
            command.add_argument("destination", type=Path, help="导出 .zip 目标路径（须位于 Gold 包外）")
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        with _locked(args.project), file_digest_cache():
            if args.command == "plan":
                result = plan(args.project, args.metric, reference=args.reference)
            elif args.command == "generate":
                result = generate(
                    args.project,
                    args.metric,
                    read_json(args.document),
                    reference_b=args.reference,
                )
            elif args.command == "ui-checks":
                doc = read_json(args.document)
                if args.merge:
                    effective_merge = True
                elif args.replace:
                    effective_merge = False
                elif isinstance(doc, dict) and "merge" in doc:
                    effective_merge = doc["merge"]
                else:
                    effective_merge = True
                result = update_ui_checks(
                    args.project,
                    doc,
                    metric_scope=args.metric,
                    reference_b=args.reference,
                    merge=effective_merge,
                )
            elif args.command == "validate":
                result = validate(args.project, args.metric, args.reference, cache_dir=args.cache)
            elif args.command == "run":
                gold = MetricGold(root(args.project))
                bound, identity = context(args.project)
                assert_gold_binding(gold, bound, identity)
                if not args.inspect_draft:
                    gold.require_formal(_infer_formal_metrics(gold, args.metric, args.case))
                candidate = resolve_reference_b(args.project, gold=gold)
                output_dir = (
                    Path(args.output).expanduser().resolve()
                    if args.output is not None
                    else _project_root(args.project) / "replica/work/gold-runs"
                )
                result = run_cases(
                    gold,
                    candidate,
                    output_dir,
                    metrics=args.metric,
                    case_ids=args.case,
                    cache_dir=args.cache,
                )
                readiness.binding(args.project)
            elif args.command == "freeze":
                result = freeze(args.project, args.metric)
            elif args.command == "export":
                result = export(args.project, args.destination)
            elif args.command == "reset-reference":
                result = reset_reference(
                    args.project,
                    args.reference,
                    reason=args.reason,
                    archive=args.archive,
                )
            elif args.command == "check":
                result = check(args.project, metric=args.metric)
            else:
                result = summary(args.project)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        bad = result.get("status") == "failed" or any(
            r.get("status") != "passed" or r.get("execution_errors")
            for r in result.get("results", [])
        )
        return 1 if bad else 0
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, re.error, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
