"""v2 Gold package bridge and five-state result summarization for blackbox pytest testing."""

from __future__ import annotations

import copy
import json
import os
import plistlib
from pathlib import Path

from ..core import HarnessError, relative_file
from ..metric_gold import METRIC_NAMES, MetricGold
from ..ui_scoring import (
    UI_METRIC_NAMES,
    UI_SUITE_METRIC,
    _finite_float,
    _mean_finite,
    normalize_u2_config,
    score_s1_checkpoint,
    score_u1_checkpoint,
    score_u2_checkpoint,
)

BLACKBOX_STATUSES = ("passed", "failed", "blocked", "invalid", "skipped")
ALL_CATALOG_METRICS = (*METRIC_NAMES, UI_SUITE_METRIC)
ALL_METRIC_NAMES = (*ALL_CATALOG_METRICS, *UI_METRIC_NAMES)


class GoldContext:
    """Read-only bridge between a v2 MetricGold package and Candidate C blackbox pytest suites."""

    def __init__(
        self,
        gold_path: str | os.PathLike,
        *,
        formal: bool = True,
        allow_validated: bool = False,
        candidate_app_path: str | os.PathLike | None = None,
    ):
        self.gold = MetricGold(gold_path, formal=formal, allow_validated=allow_validated)
        self.path = self.gold.path
        self.formal = formal
        self.allow_validated = allow_validated
        self.candidate_app_path = (
            str(Path(candidate_app_path).expanduser().resolve())
            if candidate_app_path
            else None
        )

    @property
    def u2_config(self) -> dict:
        """Normalized active v1.0-three-metrics U2 visual scoring configuration (no VLM)."""
        ui_doc = self.gold.ui_checks
        raw = ui_doc.get("u2") if isinstance(ui_doc, dict) else None
        return normalize_u2_config(raw)

    def get_ui_check(self, check_id: str) -> dict:
        """Return a deep copy of a Gold `ui_checks.json` entry by exact `id` or unambiguous `case_id`."""
        if check_id in self.gold.ui:
            return copy.deepcopy(self.gold.ui[check_id])
        matches = [
            check
            for check in self.gold.ui.values()
            if isinstance(check, dict) and check.get("case_id") == check_id
        ]
        if len(matches) == 1:
            return copy.deepcopy(matches[0])
        if len(matches) > 1:
            ids = ", ".join(str(m.get("id")) for m in matches)
            raise HarnessError(f"case_id {check_id} 对应多个 UI 检查点（{ids}），请改用精确 check_id")
        raise HarnessError(f"Gold ui_checks.json 缺少检查点：{check_id}")

    @staticmethod
    def _extract_app_brand_tokens(entry: dict | None) -> list[str]:
        tokens: list[str] = []
        if not isinstance(entry, dict):
            return tokens
        for field in ("bundle_id", "display_name", "bundle_name", "name"):
            val = entry.get(field)
            if isinstance(val, str) and val.strip():
                tokens.append(val.strip())
        has_persisted_names = any(
            isinstance(entry.get(field), str) and entry.get(field).strip()
            for field in ("display_name", "bundle_name")
        )
        has_bundle_id = isinstance(entry.get("bundle_id"), str) and bool(entry.get("bundle_id").strip())
        for path_key in ("path", "app_path"):
            raw_path = entry.get(path_key)
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            app_path = Path(raw_path).expanduser()
            if app_path.suffix == ".app" and app_path.stem:
                tokens.append(app_path.stem)
            plist_path = app_path / "Contents/Info.plist"
            if (not has_persisted_names or not has_bundle_id) and app_path.is_dir() and plist_path.is_file():
                try:
                    with plist_path.open("rb") as handle:
                        info = plistlib.load(handle)
                except (OSError, ValueError, plistlib.InvalidFileException):
                    info = None
                if isinstance(info, dict):
                    if not has_bundle_id:
                        bid = info.get("CFBundleIdentifier")
                        if isinstance(bid, str) and bid.strip():
                            tokens.append(bid.strip())
                    if not has_persisted_names:
                        for plist_key in ("CFBundleDisplayName", "CFBundleName"):
                            val = info.get(plist_key)
                            if isinstance(val, str) and val.strip():
                                tokens.append(val.strip())
        return tokens

    def _brand_tokens(
        self,
        candidate_ax: dict | None = None,
        *,
        candidate_app_path: str | os.PathLike | None = None,
    ) -> list[str]:
        tokens: list[str] = []
        manifest = self.gold.manifest if isinstance(self.gold.manifest, dict) else {}
        raw = manifest.get("brand_tokens")
        if isinstance(raw, (list, tuple)):
            tokens.extend(item.strip() for item in raw if isinstance(item, str) and item.strip())
        project_binding = manifest.get("project_binding")
        build_meta = project_binding.get("build") if isinstance(project_binding, dict) else None
        for source in (manifest.get("original_a"), manifest.get("reference_b"), build_meta):
            tokens.extend(self._extract_app_brand_tokens(source))
        resolved_cand_path = (
            str(Path(candidate_app_path).expanduser().resolve())
            if candidate_app_path
            else (self.candidate_app_path or (os.environ.get("APP_PATH", "").strip() or None))
        )
        if resolved_cand_path:
            tokens.extend(self._extract_app_brand_tokens({"path": resolved_cand_path}))
        tokens.extend(self._extract_app_brand_tokens(candidate_ax))
        unique = list(dict.fromkeys(tokens))
        unique.sort(key=lambda t: (-len(t), t))
        return unique

    def score_s1(
        self,
        check_id: str,
        candidate_ax: dict | None,
        *,
        candidate_app_path: str | os.PathLike | None = None,
        **kwargs,
    ) -> dict:
        """Score Candidate C AX snapshot against Gold S1 v2 semantic structure assertions."""
        check = self.get_ui_check(check_id)
        gold_s1 = (
            check["s1"]
            if isinstance(check.get("s1"), dict)
            else {"status": "not_applicable", "reason": "missing_s1"}
        )
        kwargs.setdefault("role_equivalence", self.gold.manifest.get("role_equivalence"))
        kwargs.setdefault("normalization", self.gold.manifest.get("normalization"))
        if "brand_tokens" not in kwargs:
            tokens = self._brand_tokens(candidate_ax, candidate_app_path=candidate_app_path)
            kwargs["brand_tokens"] = tokens or None
        return score_s1_checkpoint(gold_s1, candidate_ax, **kwargs)

    def score_u1(
        self,
        check_id: str,
        candidate_cp: dict | None,
        *,
        business_predicates=None,
        **kwargs,
    ) -> dict:
        """Score Candidate C interaction feedback (U1) for a Gold UI check."""
        check = self.get_ui_check(check_id)
        gold_u1 = (
            check["u1"]
            if isinstance(check.get("u1"), dict)
            else {"status": "not_applicable", "reason": "missing_u1"}
        )
        cp_payload = candidate_cp
        if (
            isinstance(candidate_cp, dict)
            and business_predicates is not None
            and "business_predicates" not in candidate_cp
            and check.get("metric") != UI_SUITE_METRIC
        ):
            cp_payload = dict(candidate_cp)
            if isinstance(business_predicates, bool):
                cp_payload["business_predicates"] = "passed" if business_predicates else "failed"
            else:
                cp_payload["business_predicates"] = str(business_predicates)
        kwargs.setdefault("gold_cp", check)
        kwargs.setdefault("gold_dir", self.gold.path)
        kwargs.setdefault("normalization", self.gold.manifest.get("normalization"))
        return score_u1_checkpoint(gold_u1, cp_payload, **kwargs)

    def score_u2(
        self,
        check_id: str,
        candidate_images,
        **kwargs,
    ) -> dict:
        """Score Candidate C screenshots against Gold U2 visual references (SSIM + LPIPS + PSNR)."""
        check = self.get_ui_check(check_id)
        gold_u2 = (
            check["u2"]
            if isinstance(check.get("u2"), dict)
            else {"status": "not_applicable", "reason": "missing_u2"}
        )
        if isinstance(candidate_images, (str, os.PathLike, dict)):
            images = [candidate_images]
        else:
            images = candidate_images
        kwargs.setdefault("gold_dir", self.gold.path)
        kwargs.setdefault("u2_config", self.u2_config)
        return score_u2_checkpoint(gold_u2, images, **kwargs)

    def reference_screenshots_dir(self) -> Path | None:
        """Return directory containing Gold reference screenshots if available, else None."""
        image_paths: list[Path] = []
        for check in self.gold.ui.values():
            for image in (check.get("u2") or {}).get("reference_images", []) or []:
                rel = image.get("path") if isinstance(image, dict) else None
                if not isinstance(rel, str) or not rel:
                    continue
                resolved = relative_file(self.gold.path, rel)
                if resolved.is_file():
                    image_paths.append(resolved)
        if image_paths:
            if len(image_paths) == 1:
                return image_paths[0].parent
            return Path(os.path.commonpath([str(p.parent) for p in image_paths]))
        ref_dir = self.gold.path / "evidence/ui"
        if ref_dir.is_dir() and any(ref_dir.rglob("*.png")):
            return ref_dir
        return None

    def list_targets(self) -> dict:
        """Export v2 MetricGold targets, catalogs, UI checks, and reference screenshot info."""
        ref_dir = self.reference_screenshots_dir()
        return {
            **self.gold.list_targets(),
            "u2_config": self.u2_config,
            "reference_screenshots_dir": str(ref_dir) if ref_dir is not None else None,
        }


def _record_status(record: dict) -> str:
    status = record.get("status")
    if status in BLACKBOX_STATUSES:
        return status
    return "passed" if record.get("passed") else "failed"


def _record_ui_results(record: dict) -> dict[str, list[dict]]:
    raw = record.get("ui_results")
    grouped: dict[str, list[dict]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            metric = str(key).strip().upper()
            if metric not in UI_METRIC_NAMES:
                continue
            if isinstance(value, dict):
                grouped.setdefault(metric, []).append(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        grouped.setdefault(metric, []).append(item)
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            metric = str(item.get("metric", "")).strip().upper()
            if metric not in UI_METRIC_NAMES:
                continue
            payload = item.get("result") if isinstance(item.get("result"), dict) else item
            grouped.setdefault(metric, []).append(payload)
    return grouped


def _record_metrics(record: dict) -> list[str]:
    metrics: list[str] = []
    raw = record.get("metrics")
    if raw is None and isinstance(record.get("gold"), dict):
        raw = record["gold"].get("metrics") or record["gold"].get("metric")
    if raw is None and isinstance(record.get("metric"), str):
        raw = record["metric"]
    if isinstance(raw, str) and raw.strip():
        metrics.append(raw.strip())
    elif isinstance(raw, (list, tuple)):
        metrics.extend(str(item).strip() for item in raw if isinstance(item, str) and item.strip())
    for ui_metric in _record_ui_results(record):
        if ui_metric not in metrics:
            metrics.append(ui_metric)
    return metrics


def _record_unit_id(record: dict) -> str | None:
    for key in ("case_id", "unit_id"):
        if isinstance(record.get(key), str) and record[key]:
            return record[key]
    if isinstance(record.get("gold"), dict):
        for key in ("case_id", "unit_id"):
            uid = record["gold"].get(key)
            if isinstance(uid, str) and uid:
                return uid
    return None


def summarize_blackbox_results(records: list[dict], *, gold_summary: dict | None = None) -> dict:
    """Summarize five-state blackbox pytest results with causal attribution and per-metric pass rates.

    Note: `blocked`, `invalid`, and `skipped` are never counted as passed.
    """
    items = [item for item in (records or []) if isinstance(item, dict)]
    counts = dict.fromkeys(BLACKBOX_STATUSES, 0)
    counts["total"] = len(items)
    counts["direct_failed"] = 0
    counts["cascade_blocked"] = 0
    counts["cascade"] = 0

    direct_failed_entries = []
    cascade_blocked_entries = []
    invalid_entries = []
    seen_extra_metrics: list[str] = []

    for rec in items:
        status = _record_status(rec)
        counts[status] += 1
        failure_type = rec.get("failure_type")
        unit_id = _record_unit_id(rec)
        name = rec.get("name", "")

        if status == "failed" and failure_type != "cascade":
            counts["direct_failed"] += 1
            direct_failed_entries.append({
                "name": name,
                "unit_id": unit_id,
                "message": rec.get("message") or "",
            })
        if failure_type == "cascade":
            counts["cascade"] += 1
        if status == "blocked":
            if failure_type == "cascade":
                counts["cascade_blocked"] += 1
            cascade_blocked_entries.append({
                "name": name,
                "unit_id": unit_id,
                "failure_type": failure_type or "cascade",
                "reason": rec.get("blocked_reason") or rec.get("message") or "",
                "cause": rec.get("blocked_cause"),
            })
        elif status == "invalid":
            invalid_entries.append({
                "name": name,
                "unit_id": unit_id,
                "reason": rec.get("invalid_reason") or rec.get("message") or "",
            })

        for metric in _record_metrics(rec):
            if metric not in ALL_METRIC_NAMES and metric not in seen_extra_metrics:
                seen_extra_metrics.append(metric)

    metrics_summary = {}
    for metric_name in (*ALL_METRIC_NAMES, *seen_extra_metrics):
        matching = [rec for rec in items if metric_name in _record_metrics(rec)]
        if not matching:
            continue
        m_counts = {
            state: sum(1 for rec in matching if _record_status(rec) == state)
            for state in BLACKBOX_STATUSES
        }
        m_total = len(matching)
        m_direct_failed = sum(
            1
            for rec in matching
            if _record_status(rec) == "failed" and rec.get("failure_type") != "cascade"
        )
        m_cascade = sum(1 for rec in matching if rec.get("failure_type") == "cascade")
        entry = {
            **m_counts,
            "total": m_total,
            "direct_failed": m_direct_failed,
            "cascade": m_cascade,
            "pass_rate": round(m_counts["passed"] / m_total, 4),
        }
        if metric_name in UI_METRIC_NAMES:
            structured = [
                res
                for rec in matching
                for res in _record_ui_results(rec).get(metric_name, [])
            ]
            if structured:
                applicable = [r for r in structured if r.get("status") != "not_applicable"]
                not_applicable = [r for r in structured if r.get("status") == "not_applicable"]
                ui_passed = [
                    r
                    for r in applicable
                    if r.get("status") == "passed"
                    or (r.get("status") is None and r.get("passed") is True)
                ]
                ui_invalid = [r for r in applicable if r.get("status") == "invalid"]
                ui_failed = [
                    r
                    for r in applicable
                    if r.get("status") == "failed"
                    or (r.get("status") is None and r.get("passed") is not True)
                ]
                entry["applicable_count"] = len(applicable)
                entry["not_applicable_count"] = len(not_applicable)
                entry["invalid_count"] = len(ui_invalid)
                entry["passed_count"] = len(ui_passed)
                entry["failed_count"] = len(ui_failed)
                entry["passed"] = len(ui_passed)
                entry["failed"] = len(ui_failed)
                entry["invalid"] = len(ui_invalid)
                entry["blocked"] = 0
                entry["skipped"] = len(not_applicable)
                entry["total"] = len(structured)
                entry["direct_failed"] = len(ui_failed)
                entry["cascade"] = 0
                if applicable:
                    entry["mean_score"] = round(
                        sum(float(_finite_float(r.get("score")) or 0.0) for r in applicable) / len(applicable),
                        4,
                    )
                    entry["pass_rate"] = round(len(ui_passed) / float(len(applicable)), 4)
                    entry["status"] = (
                        "invalid" if ui_invalid else ("failed" if ui_failed else "passed")
                    )
                else:
                    entry["mean_score"] = None
                    entry["pass_rate"] = None
                    entry["status"] = "not_applicable"
                if metric_name == "U1":
                    entry["transient"] = "not_measured"
                    entry["components_mean"] = {
                        comp: _mean_finite(
                            (r.get("components", {}).get(comp, {}).get("score") for r in applicable),
                            4,
                        )
                        for comp in ("timeliness", "transition", "stability")
                    }
                elif metric_name == "U2":
                    scored = [r for r in applicable if r.get("lpips_status") in {"computed", "lpips_missing"}]
                    if not scored:
                        lpips_status = "not_applicable"
                        degraded = False
                        degraded_reason = None
                    elif any(r.get("lpips_status") == "lpips_missing" for r in scored):
                        lpips_status = "lpips_missing"
                        degraded = True
                        degraded_reason = "lpips_missing"
                    else:
                        lpips_status = "computed"
                        degraded = False
                        degraded_reason = None
                    entry["lpips_status"] = lpips_status
                    entry["degraded"] = degraded
                    entry["degraded_reason"] = degraded_reason
                    entry["submetrics_mean"] = {
                        "ssim": _mean_finite((r.get("submetrics", {}).get("ssim") for r in applicable), 6),
                        "psnr_db": _mean_finite((r.get("submetrics", {}).get("psnr_db") for r in applicable), 4),
                        "lpips": _mean_finite((r.get("submetrics", {}).get("lpips") for r in applicable), 6),
                        "ssim_norm": _mean_finite((r.get("submetrics", {}).get("ssim_norm") for r in applicable), 6),
                        "psnr_norm": _mean_finite((r.get("submetrics", {}).get("psnr_norm") for r in applicable), 6),
                        "lpips_norm": _mean_finite((r.get("submetrics", {}).get("lpips_norm") for r in applicable), 6),
                    }
        metrics_summary[metric_name] = entry

    total = counts["total"]
    execution_errors = sum(bool(rec.get("execution_errors")) for rec in items)
    pass_rate = round(counts["passed"] / total, 4) if total else 0.0
    if total == 0:
        overall_status = "not_evaluated"
    elif counts["invalid"] > 0 or execution_errors > 0:
        overall_status = "invalid"
    elif counts["failed"] > 0:
        overall_status = "failed"
    elif counts["blocked"] > 0:
        overall_status = "blocked"
    elif counts["passed"] == 0 and counts["skipped"] == total:
        overall_status = "skipped"
    elif counts["passed"] == total:
        overall_status = "passed"
    else:
        overall_status = "failed"

    summary = {
        "status": overall_status,
        "counts": counts,
        "execution_errors": execution_errors,
        "pass_rate": pass_rate,
        "metrics": metrics_summary,
        "causal_attribution": {
            "direct_failed": direct_failed_entries,
            "cascade_blocked": cascade_blocked_entries,
            "invalid": invalid_entries,
        },
    }
    if gold_summary is not None:
        summary["gold"] = gold_summary
    json.dumps(summary, allow_nan=False)
    return summary
