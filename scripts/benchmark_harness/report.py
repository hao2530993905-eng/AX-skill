from __future__ import annotations

import base64
from collections import Counter
import html
import json
import re
from pathlib import Path
from urllib.parse import quote

from .core import HarnessError, now, read_json, relative_file, verify_run
from .metric_gold import METRIC_NAMES

_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_STATUS_SEVERITY = {
    "invalid": 5,
    "failed": 4,
    "blocked": 3,
    "skipped": 2,
    "passed": 1,
    "not_evaluated": 0,
}


def _exec_error_count(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, (list, tuple)):
        return len(value)
    return 0


def _has_business_cases(business_dict) -> bool:
    if not isinstance(business_dict, dict) or not business_dict:
        return False
    total = business_dict.get("total")
    if isinstance(total, int) and not isinstance(total, bool):
        return total > 0
    metrics = business_dict.get("metrics")
    if isinstance(metrics, dict) and any(isinstance(v, dict) for v in metrics.values()):
        return True
    status = business_dict.get("status")
    return bool(status) and status != "not_evaluated"


def _resolve_overall_status(business_dict, ui_suite_dict, overall_status=None) -> str:
    if isinstance(overall_status, str) and overall_status.strip():
        return overall_status.strip()
    biz_status = str(business_dict.get("status") or "not_evaluated") if business_dict else "not_evaluated"
    if not ui_suite_dict:
        return biz_status
    ui_status = str(ui_suite_dict.get("status") or "not_evaluated")
    if not _has_business_cases(business_dict):
        return ui_status
    if _STATUS_SEVERITY.get(ui_status, 4) > _STATUS_SEVERITY.get(biz_status, 4):
        return ui_status
    return biz_status


def _ui_metrics_has_rendered_data(ui_metrics) -> bool:
    if not isinstance(ui_metrics, dict):
        return False
    if ui_metrics.get("checkpoints"):
        return True
    metrics = ui_metrics.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        return False
    for name in ("S1", "U1", "U2"):
        item = metrics.get(name)
        if not isinstance(item, dict):
            continue
        if item.get("degraded"):
            return True
        if item.get("status") not in (None, "not_applicable"):
            return True
        for key in (
            "applicable_count",
            "not_applicable_count",
            "invalid_count",
            "passed_count",
            "failed_count",
        ):
            val = item.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return True
    return False


def _event_kind(event) -> str:
    if not isinstance(event, dict):
        return "unknown"
    raw = event.get("kind")
    if raw is None or raw == "":
        raw = event.get("type")
    return str(raw) if raw not in (None, "") else "unknown"


def esc(value):
    return html.escape(str(value), quote=True)


def url(relative):
    return quote(relative, safe="/")


def _safe_json_pretty(payload):
    try:
        return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError):
        return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=True, default=str)


def _image_data_uri(resolved: Path, suffix: str) -> str | None:
    mime = _IMAGE_MIME_TYPES.get(suffix)
    if not mime:
        return None
    try:
        raw = resolved.read_bytes()
    except OSError:
        return None
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def links(artifacts, root, *, external_assets: bool = False):
    if not isinstance(artifacts, (list, tuple)):
        return ""
    parts = []
    seen = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("path"), str):
            continue
        path = artifact["path"]
        checksum = str(artifact.get("sha256") or "")
        key = (path, checksum)
        if key in seen:
            continue
        seen.add(key)
        try:
            resolved = relative_file(root, path)
            if not resolved.is_file():
                continue
        except (HarnessError, OSError, TypeError, ValueError):
            continue
        suffix = Path(path).suffix.lower()
        if suffix in _IMAGE_MIME_TYPES:
            if external_assets:
                parts.append(
                    f'<a class="image-link" href="{url(path)}" data-path="{esc(path)}">'
                    f'<img loading="lazy" src="{url(path)}" alt="原始截图 {esc(checksum[:12])}"></a>'
                )
            else:
                data_uri = _image_data_uri(resolved, suffix)
                if data_uri is None:
                    continue
                parts.append(
                    f'<figure class="image-link" data-path="{esc(path)}" style="margin:12px 0">'
                    f'<img loading="lazy" src="{data_uri}" data-path="{esc(path)}" '
                    f'alt="原始截图 {esc(checksum[:12])}">'
                    f'<figcaption style="font:11px Menlo,monospace;color:var(--muted);margin-top:4px">'
                    f'{esc(path)}</figcaption></figure>'
                )
        else:
            parts.append(f'<a class="file" href="{url(path)}">{esc(Path(path).name)}</a>')
    return "".join(parts)


def _fmt_score(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value:.4f}"


def _fmt_pct(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value * 100:.1f}%"


def _fmt_psnr(psnr_db, psnr_norm=None):
    if not isinstance(psnr_db, bool) and isinstance(psnr_db, (int, float)):
        return f"{psnr_db:.2f} dB"
    if not isinstance(psnr_norm, bool) and isinstance(psnr_norm, (int, float)) and psnr_norm == 1.0:
        return "exact"
    return "—"


def _render_ui_metric_cards(ui_metrics):
    if not isinstance(ui_metrics, dict):
        return []
    metrics = ui_metrics.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        return []
    formula = ui_metrics.get("formula") if isinstance(ui_metrics.get("formula"), dict) else {}
    cards = []
    for name in ("S1", "U1", "U2"):
        item = metrics.get(name)
        if not isinstance(item, dict):
            continue
        status = item.get("status", "not_applicable")
        mean_text = _fmt_score(item.get("mean_score"))
        rate_text = _fmt_pct(item.get("pass_rate"))
        applicable = item.get("applicable_count", 0)
        not_applicable = item.get("not_applicable_count", 0)
        invalid = item.get("invalid_count", 0)
        passed = item.get("passed_count", 0)
        failed = item.get("failed_count", 0)
        extra_lines = []
        if name == "U1":
            comps = item.get("components_mean") if isinstance(item.get("components_mean"), dict) else {}
            extra_lines.append(
                f'<span>timeliness {esc(_fmt_score(comps.get("timeliness")))}'
                f' · transition {esc(_fmt_score(comps.get("transition")))}'
                f' · stability {esc(_fmt_score(comps.get("stability")))}</span>'
            )
            transient = item.get("transient", "not_measured")
            extra_lines.append(f'<span>transient: {esc(transient)}</span>')
        elif name == "U2":
            subs = item.get("submetrics_mean") if isinstance(item.get("submetrics_mean"), dict) else {}
            ssim_text = _fmt_score(subs.get("ssim"))
            psnr_text = _fmt_psnr(subs.get("psnr_db"), subs.get("psnr_norm"))
            lpips_text = _fmt_score(subs.get("lpips"))
            extra_lines.append(
                f'<span>SSIM {esc(ssim_text)} · PSNR {esc(psnr_text)} · LPIPS {esc(lpips_text)}</span>'
            )
            formula_ver = formula.get("u2_formula_version")
            if item.get("degraded"):
                reason = (
                    item.get("degraded_reason")
                    or formula.get("degraded_reason")
                    or item.get("lpips_status")
                    or "lpips_missing"
                )
                extra_lines.append(
                    f'<span class="ui-degraded-badge" style="color:var(--orange);font-weight:600">'
                    f'降级: {esc(reason)}</span>'
                )
            elif formula_ver:
                extra_lines.append(
                    f'<span>formula: {esc(formula_ver)} · lpips: {esc(item.get("lpips_status", "not_applicable"))}</span>'
                )
        cards.append(
            f'<div class="metric-card metric-card-ui" data-metric="{esc(name)}">'
            f'<strong>{esc(name)}</strong>'
            f'<span>均分 {esc(mean_text)} · 通过率 {esc(rate_text)} · {esc(status)}</span>'
            f'<span>适用 {esc(applicable)}（通过 {esc(passed)} / 失败 {esc(failed)} / 无效 {esc(invalid)}）· 不适用 {esc(not_applicable)}</span>'
            f'{"".join(extra_lines)}'
            f'</div>'
        )
    return cards


def _render_ui_suite_card(ui_suite):
    if not isinstance(ui_suite, dict) or not ui_suite:
        return ""
    metric_label = str(ui_suite.get("metric") or "UI")
    status = str(ui_suite.get("status") or "not_evaluated")
    counts = ui_suite.get("counts") if isinstance(ui_suite.get("counts"), dict) else {}
    passed = counts.get("passed", 0)
    failed = counts.get("failed", 0)
    blocked = counts.get("blocked", 0)
    invalid = counts.get("invalid", 0)
    skipped = counts.get("skipped", 0)
    total = ui_suite.get("total", 0)
    rate = _fmt_pct(ui_suite.get("pass_rate"))
    err_count = _exec_error_count(ui_suite.get("execution_errors"))
    if status == "passed":
        badge_style = (
            "border:1px solid var(--green);color:var(--green);"
            "padding:1px 6px;font:10px Menlo,monospace"
        )
    elif status in {"failed", "invalid", "blocked"}:
        badge_style = (
            "border:1px solid var(--orange);color:var(--orange);"
            "padding:1px 6px;font:10px Menlo,monospace"
        )
    else:
        badge_style = (
            "border:1px solid var(--line);color:var(--muted);"
            "padding:1px 6px;font:10px Menlo,monospace"
        )
    return (
        f'<div class="metric-card metric-card-ui-suite" data-metric="{esc(metric_label)}">'
        f'<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">'
        f'<strong>{esc(metric_label)} 套件</strong>'
        f'<span class="ui-suite-status" style="{badge_style}">{esc(status)}</span>'
        f'</div>'
        f'<span>通过 {esc(passed)}/{esc(total)} ({esc(rate)})</span>'
        f'<span>失败 {esc(failed)} · 阻断 {esc(blocked)} · 无效 {esc(invalid)} · 跳过 {esc(skipped)}</span>'
        f'<span>清理/进程错误 {esc(err_count)}</span>'
        f'</div>'
    )


def render_metrics(
    business,
    ui_metrics=None,
    *,
    ui_suite=None,
    overall_status=None,
    pytest_args=None,
    warnings=None,
):
    business_dict = business if isinstance(business, dict) else {}
    ui_suite_dict = ui_suite if isinstance(ui_suite, dict) and ui_suite else None
    business_ran = _has_business_cases(business_dict)
    ui_only = ui_suite_dict is not None and not business_ran
    full_run = ui_suite_dict is not None and business_ran
    run_mode = "ui-only" if ui_only else ("full" if full_run else "business-only")

    metrics = business_dict.get("metrics") or {}
    show_ui_cards = ui_suite_dict is not None or _ui_metrics_has_rendered_data(ui_metrics)
    ui_cards = _render_ui_metric_cards(ui_metrics) if show_ui_cards else []
    ui_suite_card = _render_ui_suite_card(ui_suite_dict) if ui_suite_dict is not None else ""

    notices = []
    if isinstance(ui_metrics, dict) and ui_cards:
        u2_meta = (ui_metrics.get("metrics") or {}).get("U2") or {}
        formula = ui_metrics.get("formula") if isinstance(ui_metrics.get("formula"), dict) else {}
        if u2_meta.get("degraded"):
            reason = (
                u2_meta.get("degraded_reason")
                or formula.get("degraded_reason")
                or u2_meta.get("lpips_status")
                or "lpips_missing"
            )
            notices.append(
                f'<p class="ui-degraded-notice" style="margin:8px 0;padding:8px 12px;'
                f'border-left:3px solid var(--orange);background:#f5ebe6;font-size:12px">'
                f'<strong>U2 降级模式（degraded_reason={esc(reason)}）</strong>：'
                f'当前环境缺少 LPIPS/PyTorch 视觉依赖，U2 已自动回退至 SSIM/PSNR 降级评分；'
                f'如需完整三指标评估，请执行 <code>uv sync --extra visual</code> 或 '
                f'<code>pip install \'.[visual]\'</code>。</p>'
            )

    clean_pytest_args = (
        [str(arg) for arg in pytest_args]
        if isinstance(pytest_args, (list, tuple)) and pytest_args
        else []
    )
    if clean_pytest_args:
        notices.append(
            f'<p class="pytest-args-banner" style="margin:8px 0;padding:8px 12px;'
            f'border-left:3px solid var(--green);background:#ebece3;font-size:12px">'
            f'<strong>pytest_args:</strong> <code>{esc(" ".join(clean_pytest_args))}</code></p>'
        )

    merged_warnings = []
    if isinstance(warnings, (list, tuple)):
        raw_warnings = list(warnings)
    else:
        raw_warnings = []
        if isinstance(business_dict.get("warnings"), (list, tuple)):
            raw_warnings.extend(business_dict["warnings"])
        if isinstance((ui_suite_dict or {}).get("warnings"), (list, tuple)):
            raw_warnings.extend(ui_suite_dict["warnings"])
    for warn in raw_warnings:
        if isinstance(warn, dict):
            merged_warnings.append(warn)
    for warn in merged_warnings:
        code = warn.get("code", "warning")
        msg = warn.get("message") or code
        notices.append(
            f'<p class="diagnostic-warning-banner" style="margin:8px 0;padding:8px 12px;'
            f'border-left:3px solid var(--orange);background:#f5ebe6;font-size:12px;color:var(--orange)">'
            f'<strong>诊断警告 [{esc(code)}]</strong>：{esc(msg)}</p>'
        )

    if not business_dict and not ui_suite_card and not ui_cards and not notices:
        return ""
    cards = []
    if not ui_only:
        for name in METRIC_NAMES:
            item = metrics.get(name)
            if isinstance(item, dict):
                rate = _fmt_pct(item.get("pass_rate"))
                cards.append(
                    f'<div class="metric-card metric-card-business" data-metric="{esc(name)}">'
                    f'<strong>{esc(name)}</strong>'
                    f'<span>通过 {esc(item.get("passed", 0))}/{esc(item.get("total", 0))} ({esc(rate)})</span>'
                    f'<span>失败 {esc(item.get("failed", 0))} · 阻断 {esc(item.get("blocked", 0))} · 无效 {esc(item.get("invalid", 0))} · 跳过 {esc(item.get("skipped", 0))}</span>'
                    f'<span>清理/进程错误 {esc(item.get("execution_errors", 0))}</span>'
                    f'</div>'
                )
            else:
                cards.append(
                    f'<div class="metric-card metric-card-business" data-metric="{esc(name)}">'
                    f'<strong>{esc(name)}</strong>'
                    f'<span>未选择 / 未运行</span>'
                    f'</div>'
                )
    if ui_suite_card:
        cards.append(ui_suite_card)
    cards.extend(ui_cards)

    mode_note = (
        '<p class="ui-only-note" style="margin:6px 0 10px;font-size:12px;color:var(--muted)">'
        '本次为仅 UI 套件运行，未选择 F1/F2/D1/D3/D4 业务指标。</p>'
        if ui_only
        else ""
    )

    details = []
    if isinstance(ui_metrics, dict) and ui_cards:
        formula = ui_metrics.get("formula") if isinstance(ui_metrics.get("formula"), dict) else {}
        formula_ver = formula.get("u2_formula_version", "v1.0-three-metrics")
        cp_count = len(ui_metrics.get("checkpoints") or [])
        details.append(
            f'<details><summary>界面自动评分明细（S1 / U1 / U2 · {cp_count} 检查点 · {esc(formula_ver)}）</summary>'
            f'<pre>{esc(_safe_json_pretty(ui_metrics))}</pre></details>'
        )

    heading_parts = []
    if ui_only:
        heading_title = "UI 套件与界面评分汇总"
        resolved_status = _resolve_overall_status(business_dict, ui_suite_dict, overall_status)
        heading_parts.append(
            f'metric-cases v2 · UI 套件 {esc(resolved_status)} · '
            f'通过率 {esc(_fmt_pct(ui_suite_dict.get("pass_rate")))}'
        )
    elif full_run:
        heading_title = "业务指标与 UI 评分汇总"
        resolved_status = _resolve_overall_status(business_dict, ui_suite_dict, overall_status)
        heading_parts.append(
            f'metric-cases v2 · 总体 {esc(resolved_status)} · '
            f'业务通过率 {esc(_fmt_pct(business_dict.get("pass_rate")))} · '
            f'UI 套件通过率 {esc(_fmt_pct(ui_suite_dict.get("pass_rate")))}'
        )
    else:
        heading_title = "业务指标与 UI 评分汇总"
        if business_dict:
            resolved_status = _resolve_overall_status(business_dict, None, overall_status)
            heading_parts.append(
                f'metric-cases v2 · 总体 {esc(resolved_status)} · '
                f'通过率 {esc(_fmt_pct(business_dict.get("pass_rate")))}'
            )
    if isinstance(ui_metrics, dict) and ui_cards:
        u2_meta = (ui_metrics.get("metrics") or {}).get("U2") or {}
        formula = ui_metrics.get("formula") if isinstance(ui_metrics.get("formula"), dict) else {}
        if u2_meta.get("degraded"):
            reason = (
                u2_meta.get("degraded_reason")
                or formula.get("degraded_reason")
                or "lpips_missing"
            )
            heading_parts.append(f'UI: {esc(reason)}')
        else:
            heading_parts.append("UI: S1/U1/U2")
    heading_meta = " · ".join(heading_parts)
    return (
        f'<article class="attempt metrics-summary" data-run-mode="{esc(run_mode)}">'
        f'<div class="attempt-heading"><h3>{heading_title}</h3><span>{heading_meta}</span></div>'
        f'{"".join(notices)}'
        f'{mode_note}'
        f'<div class="metrics-grid">{"".join(cards)}</div>{"".join(details)}</article>'
    )


def _render_checkpoint_ui_scores(cp_ui):
    if not isinstance(cp_ui, dict):
        return ""
    chips = []
    for name in ("S1", "U1", "U2"):
        entry = cp_ui.get(name)
        if not isinstance(entry, dict):
            continue
        status = entry.get("status", "not_applicable")
        score_text = _fmt_score(entry.get("score"))
        detail_parts = [f"{status}"]
        if entry.get("score") is not None:
            detail_parts.append(score_text)
        if name == "S1" and status != "not_applicable":
            detail_parts.append(f'{entry.get("matched_assertions", 0)}/{entry.get("total_assertions", 0)}')
        elif name == "U1":
            if status != "not_applicable":
                comps = entry.get("components") if isinstance(entry.get("components"), dict) else {}
                t_s = _fmt_score((comps.get("timeliness") or {}).get("score"))
                tr_s = _fmt_score((comps.get("transition") or {}).get("score"))
                st_s = _fmt_score((comps.get("stability") or {}).get("score"))
                detail_parts.append(f"T={t_s}/Tr={tr_s}/St={st_s}")
            detail_parts.append(f'transient: {entry.get("transient", "not_measured")}')
        elif name == "U2" and status != "not_applicable":
            subs = entry.get("submetrics") if isinstance(entry.get("submetrics"), dict) else {}
            if subs:
                detail_parts.append(
                    f'SSIM={_fmt_score(subs.get("ssim"))} '
                    f'PSNR={_fmt_psnr(subs.get("psnr_db"), subs.get("psnr_norm"))} '
                    f'LPIPS={_fmt_score(subs.get("lpips"))}'
                )
            if entry.get("degraded"):
                detail_parts.append(f'degraded:{entry.get("degraded_reason") or "lpips_missing"}')
        badge_style = (
            "border:1px solid var(--orange);color:var(--orange);"
            if status in {"failed", "invalid"} or entry.get("degraded")
            else "border:1px solid var(--line);color:var(--ink);"
        )
        chips.append(
            f'<span class="ui-cp-chip" style="display:inline-block;padding:2px 8px;margin:4px 6px 4px 0;'
            f'font:11px Menlo,monospace;background:#ebece3;{badge_style}">'
            f'<strong>{esc(name)}</strong> {esc(" · ".join(detail_parts))}</span>'
        )
    if not chips:
        return ""
    detail_payload = {k: cp_ui[k] for k in ("S1", "U1", "U2") if k in cp_ui}
    return (
        f'<div class="checkpoint-ui-metrics">{"".join(chips)}</div>'
        f'<details><summary>界面评分明细（S1 / U1 / U2）</summary>'
        f'<pre>{esc(_safe_json_pretty(detail_payload))}</pre></details>'
    )


def _lookup_candidate_capture(check_id, case_id, ui_captures, case_captures, case_id_counts):
    """Look up candidate UI capture by exact check_id or unambiguous case_id fallback."""
    cap = ui_captures.get(check_id) if isinstance(ui_captures, dict) else None
    if not isinstance(cap, dict) and isinstance(case_captures, dict):
        cap = case_captures.get(check_id)
    if (
        not isinstance(cap, dict)
        and case_id is not None
        and case_id_counts[str(case_id)] == 1
    ):
        key = str(case_id)
        if isinstance(ui_captures, dict):
            cap = ui_captures.get(key)
        if not isinstance(cap, dict) and isinstance(case_captures, dict):
            cap = case_captures.get(key)
    return cap if isinstance(cap, dict) else None


def _render_ui_evidence_block(check_id, gold_check, ui_cp, capture, run_path, *, external_assets: bool = False):
    label = (gold_check or {}).get("label") or (ui_cp or {}).get("label") or ""
    heading_label = f"{check_id} — {label}" if label else check_id
    capture_status = (ui_cp or {}).get("capture_status") or (capture or {}).get("capture_status") or "missing"
    scores_html = _render_checkpoint_ui_scores(ui_cp)

    b_artifacts = []
    if isinstance(gold_check, dict):
        u2_block = gold_check.get("u2") if isinstance(gold_check.get("u2"), dict) else {}
        ref_images = u2_block.get("reference_images") if isinstance(u2_block.get("reference_images"), list) else []
        for image in ref_images:
            if isinstance(image, dict) and isinstance(image.get("path"), str):
                b_artifacts.append({**image, "path": "gold/" + image["path"]})
        s1_block = gold_check.get("s1") if isinstance(gold_check.get("s1"), dict) else {}
        s1_ev = s1_block.get("evidence")
        if isinstance(s1_ev, dict) and isinstance(s1_ev.get("ax"), str):
            b_artifacts.append({"path": "gold/" + s1_ev["ax"], "sha256": s1_ev.get("sha256", "")})
        u1_block = gold_check.get("u1") if isinstance(gold_check.get("u1"), dict) else {}
        before_ax = u1_block.get("before_ax")
        if isinstance(before_ax, dict) and isinstance(before_ax.get("path"), str):
            b_artifacts.append({"path": "gold/" + before_ax["path"], "sha256": before_ax.get("sha256", "")})

    c_artifacts = []
    if isinstance(capture, dict):
        cap_images = capture.get("images") if isinstance(capture.get("images"), list) else []
        for image in cap_images:
            if isinstance(image, dict) and isinstance(image.get("path"), str):
                c_artifacts.append(image)
        ax_ref = capture.get("ax") if isinstance(capture.get("ax"), dict) else capture.get("final_ax")
        if isinstance(ax_ref, dict) and isinstance(ax_ref.get("path"), str):
            c_artifacts.append(ax_ref)
        if isinstance(capture.get("before_ax"), dict) and isinstance(capture["before_ax"].get("path"), str):
            c_artifacts.append(capture["before_ax"])

    b_html = links(b_artifacts, run_path, external_assets=external_assets) or '<span class="muted">无 B 参考证据</span>'
    c_html = links(c_artifacts, run_path, external_assets=external_assets) or '<span class="muted">无 C 采集证据</span>'
    return (
        f'<div class="checkpoint">'
        f'<div class="checkpoint-heading"><strong>{esc(heading_label)}</strong>'
        f'<span>capture: {esc(capture_status)}</span></div>'
        f'{scores_html}'
        f'<div class="comparison">'
        f'<section><h4>B / 参考 (reference_b)</h4>{b_html}</section>'
        f'<section><h4>C / 候选</h4>{c_html}</section>'
        f'</div></div>'
    )


def _resolve_ui_metrics(run, results):
    if not isinstance(results, dict):
        return None
    if isinstance(results.get("ui_metrics"), dict):
        return results["ui_metrics"]
    ui_path = run.path / "gold/ui_checks.json"
    if not ui_path.is_file():
        return None
    try:
        from .ui_scoring import summarize_v2_ui_metrics
        manifest_path = run.path / "gold/manifest.json"
        gold_manifest = read_json(manifest_path) if manifest_path.is_file() else {}
        gold_input = {
            "root": run.path / "gold",
            "manifest": gold_manifest if isinstance(gold_manifest, dict) else {},
            "ui_checks": read_json(ui_path),
        }
        return summarize_v2_ui_metrics(gold_input, results, artifacts_dir=run.path)
    except Exception:
        return None


def _event_summary(event):
    kind = _event_kind(event)
    if kind == "candidate_delivered":
        ident = event.get("identity") if isinstance(event.get("identity"), dict) else {}
        return f'{ident.get("bundle_id", "")} · {event.get("candidate_source", "")}'.strip(" ·")
    if kind == "gold_snapshotted":
        return f'{event.get("gold_id", "")} ({event.get("status", "")}) · {event.get("file_count", 0)} files'
    if kind == "run_started":
        metrics = ",".join(event.get("selected_metrics") or [])
        flags = []
        if event.get("inspect_draft"):
            flags.append("inspect_draft")
        if event.get("allow_validated"):
            flags.append("allow_validated")
        if event.get("tests_root_present"):
            flags.append("tests_override")
        pytest_args = event.get("pytest_args")
        if isinstance(pytest_args, list) and pytest_args:
            flags.append(f"pytest_args={' '.join(str(a) for a in pytest_args)}")
        suffix = f' · {", ".join(flags)}' if flags else ""
        return f'{event.get("mode", "")} · metrics={metrics or "none"} · {len(event.get("selected_cases") or [])} cases{suffix}'
    if kind == "case_executed":
        return f'{event.get("metric", "")}/{event.get("case_id", "")} · {event.get("status", "")}'
    if kind == "business_summary":
        biz = event.get("business") if isinstance(event.get("business"), dict) else {}
        return f'{biz.get("status", "")} · pass_rate={_fmt_pct(biz.get("pass_rate"))}'
    if kind == "ui_suite_summary":
        suite = event.get("ui_suite") if isinstance(event.get("ui_suite"), dict) else event
        status = suite.get("status", "")
        counts = suite.get("counts") if isinstance(suite.get("counts"), dict) else {}
        total = suite.get("total")
        passed = counts.get("passed", 0)
        pass_rate = _fmt_pct(suite.get("pass_rate"))
        err_count = _exec_error_count(suite.get("execution_errors"))
        parts = []
        if status not in (None, ""):
            parts.append(str(status))
        if not isinstance(total, bool) and isinstance(total, int):
            parts.append(f"{passed}/{total}")
        parts.append(f"pass_rate={pass_rate}")
        if err_count:
            parts.append(f"errors={err_count}")
        return " · ".join(parts)
    if kind == "ui_metrics_summary":
        metrics = event.get("metrics") if isinstance(event.get("metrics"), dict) else {}
        formula = event.get("formula") if isinstance(event.get("formula"), dict) else {}
        parts = []
        for name in ("S1", "U1", "U2"):
            item = metrics.get(name)
            if isinstance(item, dict):
                val = _fmt_score(item.get("mean_score")) if item.get("mean_score") is not None else item.get("status", "—")
                reason = (
                    item.get("degraded_reason")
                    or formula.get("degraded_reason")
                    or item.get("lpips_status")
                    or "lpips_missing"
                )
                suffix = f" ({reason})" if name == "U2" and item.get("degraded") else ""
                parts.append(f"{name}={val}{suffix}")
        return " · ".join(parts)
    if kind == "diagnostic_warning":
        code = event.get("code", "warning")
        msg = event.get("message", "")
        return f"{code} · {msg}".strip(" ·")
    summary = event.get("code", event.get("error", ""))
    return "" if summary is None else str(summary)


def _safe_read_events(run):
    events = []
    try:
        for event in run.events():
            if isinstance(event, dict):
                events.append(event)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, ValueError):
        pass
    return events


def _safe_read_json_dict(path: Path):
    if not path.is_file():
        return None
    try:
        parsed = read_json(path)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def report(run, *, external_assets: bool = False):
    events = _safe_read_events(run)
    case_events = [event for event in events if _event_kind(event) == "case_executed"]
    issues = [
        event
        for event in events
        if _event_kind(event) in {"capture_gap", "diagnostic_warning"}
        or (
            _event_kind(event) == "case_executed"
            and (event.get("status") != "passed" or bool(event.get("execution_errors")))
        )
    ]
    integrity = verify_run(run)
    result_path = run.path / "harness_run.json"
    results = _safe_read_json_dict(result_path)
    ui_metrics = _resolve_ui_metrics(run, results)
    ui_suite = (
        results.get("ui_suite")
        if isinstance(results, dict)
        and isinstance(results.get("ui_suite"), dict)
        and results.get("ui_suite")
        else None
    )
    overall_status = (
        results.get("overall_status")
        if isinstance(results, dict) and isinstance(results.get("overall_status"), str)
        else None
    )

    timeline = []
    for index, event in enumerate(events):
        kind = _event_kind(event)
        summary = _event_summary(event)
        payload = _safe_json_pretty(event)
        search_text = " ".join(
            str(x)
            for x in (kind, summary, event.get("case_id", ""), event.get("metric", ""))
            if x
        ).lower()
        timeline.append(
            f'<article class="event {"gap" if event in issues else ""}" data-kind="{esc(kind)}" '
            f'data-search="{esc(search_text)}">'
            f'<span class="sequence">{index + 1:05d}</span><div class="event-body">'
            f'<div class="event-heading"><strong>{esc(kind)}</strong><time>{esc(event.get("recorded_at", ""))}</time></div>'
            f'<p>{esc(summary)}</p>{links(event.get("artifacts", []), run.path, external_assets=external_assets)}'
            f'<details><summary>原始字段与证据引用</summary><pre>{esc(payload)}</pre></details></div></article>'
        )

    comparisons = []
    ui_check_count = len((ui_metrics or {}).get("checkpoints") or []) if isinstance(ui_metrics, dict) else 0
    passed_count = 0

    if isinstance(results, dict):
        ui_doc = _safe_read_json_dict(run.path / "gold/ui_checks.json")
        raw_checks = ui_doc.get("checks") if isinstance(ui_doc, dict) else None
        gold_ui_checks = raw_checks if isinstance(raw_checks, list) else []
        gold_ui_by_id = {c["id"]: c for c in gold_ui_checks if isinstance(c, dict) and "id" in c}
        case_id_counts = Counter(
            str(c["case_id"]) for c in gold_ui_checks if isinstance(c, dict) and c.get("case_id") is not None
        )
        ui_cp_by_id = {
            cp["id"]: cp
            for cp in ((ui_metrics or {}).get("checkpoints") or [])
            if isinstance(cp, dict) and "id" in cp
        }
        ui_captures = results.get("ui_captures") if isinstance(results.get("ui_captures"), dict) else {}

        checks_by_case: dict[str, list[str]] = {}
        global_checks: list[str] = []
        placed_check_ids: set[str] = set()
        for check in gold_ui_checks:
            if not isinstance(check, dict) or "id" not in check:
                continue
            cid = check["id"]
            case_ref = check.get("case_id")
            has_case_fallback = (
                case_ref is not None
                and case_id_counts[str(case_ref)] == 1
                and str(case_ref) in ui_captures
            )
            if cid not in ui_cp_by_id and cid not in ui_captures and not has_case_fallback:
                continue
            placed_check_ids.add(cid)
            if case_ref:
                checks_by_case.setdefault(str(case_ref), []).append(cid)
            else:
                global_checks.append(cid)
        for cid, cp in ui_cp_by_id.items():
            if cid in placed_check_ids:
                continue
            placed_check_ids.add(cid)
            case_ref = cp.get("case_id")
            if case_ref:
                checks_by_case.setdefault(str(case_ref), []).append(cid)
            else:
                global_checks.append(cid)

        case_results = results.get("results") if isinstance(results.get("results"), list) else []
        passed_count = sum(1 for r in case_results if isinstance(r, dict) and r.get("status") == "passed")

        for case in case_results:
            if not isinstance(case, dict):
                continue
            cid = str(case.get("case_id", ""))
            metric = str(case.get("metric", ""))
            status = str(case.get("status", "not_evaluated"))
            exit_code = case.get("pytest_exit_code")
            exec_errors = case.get("execution_errors") if isinstance(case.get("execution_errors"), list) else []

            case_dir_rel = f"cases/{cid}"
            case_files = []
            for fname in ("pytest.log", "command.json", "result.json", "toolkit-results.json"):
                rel = f"{case_dir_rel}/{fname}"
                try:
                    resolved = relative_file(run.path, rel)
                    if resolved.is_file():
                        case_files.append({"path": rel, "sha256": ""})
                except (HarnessError, OSError, TypeError, ValueError):
                    continue
            files_html = links(case_files, run.path, external_assets=external_assets)

            msg_parts = []
            if case.get("message"):
                msg_parts.append(f'<details><summary>pytest 输出详情</summary><pre>{esc(case["message"])}</pre></details>')
            if exec_errors:
                msg_parts.append(
                    f'<p class="error">执行/清理错误：{esc(json.dumps(exec_errors, ensure_ascii=False))}</p>'
                )

            ui_blocks = [
                _render_ui_evidence_block(
                    chk_id,
                    gold_ui_by_id.get(chk_id),
                    ui_cp_by_id.get(chk_id),
                    _lookup_candidate_capture(
                        chk_id,
                        cid,
                        ui_captures,
                        case.get("ui_captures"),
                        case_id_counts,
                    ),
                    run.path,
                    external_assets=external_assets,
                )
                for chk_id in checks_by_case.get(cid, [])
            ]

            comparisons.append(
                f'<article class="attempt" data-metric="{esc(metric)}" data-case="{esc(cid)}">'
                f'<div class="attempt-heading"><h3>{esc(metric)} / {esc(cid)}</h3>'
                f'<span>{esc(status)} · exit={esc(exit_code)} · errors={len(exec_errors)}</span></div>'
                f'<div class="case-artifacts">{files_html}</div>'
                f'{"".join(msg_parts)}{"".join(ui_blocks)}</article>'
            )

        if global_checks:
            global_blocks = [
                _render_ui_evidence_block(
                    chk_id,
                    gold_ui_by_id.get(chk_id),
                    ui_cp_by_id.get(chk_id),
                    ui_captures.get(chk_id) if isinstance(ui_captures.get(chk_id), dict) else None,
                    run.path,
                    external_assets=external_assets,
                )
                for chk_id in global_checks
            ]
            comparisons.append(
                f'<article class="attempt">'
                f'<div class="attempt-heading"><h3>全局 UI 检查点 (B vs C)</h3>'
                f'<span>{len(global_checks)} 项</span></div>'
                f'{"".join(global_blocks)}</article>'
            )

    run_pytest_args = (
        results.get("pytest_args")
        if isinstance(results, dict) and "pytest_args" in results
        else run.manifest.get("pytest_args")
    )
    run_warnings = None
    if isinstance(results, dict):
        if isinstance(results.get("warnings"), list):
            run_warnings = results["warnings"]
        else:
            combined_warnings = []
            biz_w = results.get("business", {}).get("warnings") if isinstance(results.get("business"), dict) else None
            if isinstance(biz_w, list):
                combined_warnings.extend(biz_w)
            ui_w = ui_suite.get("warnings") if isinstance(ui_suite, dict) else None
            if isinstance(ui_w, list):
                combined_warnings.extend(ui_w)
            if combined_warnings:
                run_warnings = combined_warnings
    manifest = _safe_json_pretty(run.manifest)
    template = Path(__file__).with_name("assets") / "report.html"
    css = template.with_suffix(".css").read_text(encoding="utf-8")
    script = template.with_suffix(".js").read_text(encoding="utf-8")
    replacements = {
        "RUN_ID": esc(run.manifest.get("run_id", "")),
        "STATE": esc(run.manifest.get("state", "unknown")),
        "GENERATED": esc(now()),
        "CASE_COUNT": str(len(case_events)),
        "PASSED_COUNT": str(passed_count),
        "UI_CHECK_COUNT": str(ui_check_count),
        "ISSUE_COUNT": str(len(issues)),
        "INTEGRITY": esc(integrity["integrity"]),
        "MANIFEST": esc(manifest),
        "TIMELINE": "".join(timeline),
        "CSS": css,
        "SCRIPT": script,
        "RESULT_LINK": '<a href="harness_run.json">harness_run.json ↗</a>' if results else "",
        "METRICS": render_metrics(
            results.get("business") if isinstance(results, dict) else None,
            ui_metrics,
            ui_suite=ui_suite,
            overall_status=overall_status,
            pytest_args=run_pytest_args,
            warnings=run_warnings,
        ),
        "COMPARISONS": "".join(comparisons) or '<p class="empty">尚无正式评测用例结果。</p>',
        "ISSUES": "".join(
            f'<li><code>{esc(item.get("code", item.get("case_id", _event_kind(item))))}</code>'
            f'<span>{esc(item.get("recorded_at", ""))}</span></li>'
            for item in issues
        )
        or "<li>本次评测尚未报告异常。</li>",
    }
    content = template.read_text(encoding="utf-8")
    content = re.sub(r"{{([A-Z_]+)}}", lambda match: replacements[match.group(1)], content)
    path = run.path / "report.html"
    path.write_text(content, encoding="utf-8")
    output = {
        "path": str(path),
        "external_assets": bool(external_assets),
        "events": len(events),
        "cases": len(case_events),
        "passed": passed_count,
        "ui_checks": ui_check_count,
        "issues": len(issues),
        "integrity": integrity,
        "business": results.get("business") if isinstance(results, dict) else None,
        "ui_metrics": ui_metrics,
    }
    if ui_suite is not None:
        output["ui_suite"] = ui_suite
    if overall_status is not None:
        output["overall_status"] = overall_status
    return output
