"""Deterministic automated UI scoring for Benchmark Gold (S1, U1, U2; no VLM).

Provides:
- S1 (`score_s1_checkpoint`): UI semantic structure assertions against Candidate C AX snapshots.
- U1 (`score_u1_checkpoint`): Interaction feedback scoring (timeliness, state transition, stability;
  transient UI feedback is explicitly reported as ``"not_measured"``).
- U2 (`score_u2_checkpoint`): Visual similarity scoring using Wang et al. (2004) SSIM (0.35),
  pluggable LPIPS (0.35), and PSNR (0.30). Built-in SSIM & PSNR work with stdlib-only fallbacks
  and accelerate via ``numpy``/``PIL`` when installed; missing LPIPS cleanly falls back to
  SSIM-dominant weighting (SSIM 0.85 + PSNR 0.15) and marks ``lpips_status="lpips_missing"``.
- Run-level aggregation (`summarize_ui_metrics`): strict JSON-safe rollup across checkpoints.
"""

from __future__ import annotations

import importlib.util
import json
import math
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import zlib
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Callable

from .core import HarnessError, digest, read_json, relative_file, require, sha256
from .rules import (
    CHROME_SUBROLES,
    DYNAMIC_TOKEN,
    INTERACTIVE_ACTIONS,
    INTERACTIVE_ROLES,
    MENU_ROLES,
    MENU_ROOT_ROLES,
    ROLE_GROUPS,
    SKIPPED_LAYOUT_ROLES,
    _selector_uses_app_name,
    _without_ax_layout,
    count_list_items,
    effective_role_group,
    normalize_label,
    normalize_text,
    normalized,
    replace_app_name,
    same,
    select,
)

UI_METRIC_NAMES = ("S1", "U1", "U2")
UI_SUITE_METRIC = "UI"
S1_SCHEMA_VERSION = 2
S1_MODE = "semantic_v2"
S1_PASS_THRESHOLD = 0.85
UI_CHECKS_SCHEMA_VERSION = 2
UI_CHECKS_FORMAT = "metric-ui-checks"
U2_FORMULA_VERSION = "v1.0-three-metrics"
U2_WEIGHTS = {"ssim": 0.35, "lpips": 0.35, "psnr": 0.30}
U2_FALLBACK_WEIGHTS = {"ssim": 0.85, "psnr": 0.15}
U2_NORMALIZATION = {
    "ssim": "clip(x,0,1)",
    "lpips": "exp(-x/0.5)",
    "psnr": "clip((x-15)/30,0,1)",
}
U2_PASS_THRESHOLD = 0.75

_MENU_ALL_ROLES = MENU_ROLES | MENU_ROOT_ROLES
_S1_FAILURE_LIMIT = 20
_S1_UNNAMED_PRIMARY_GROUPS = frozenset({"text_input", "slider", "choice_group"})
_S1_LEAF_SKIPPED_ROLES = frozenset({
    "AXScrollBar",
    "AXValueIndicator",
    "AXSplitter",
    "AXGrowArea",
    "AXColumn",
    "AXHeader",
    "AXUnknown",
})
_S1_LAYOUT_WRAPPER_ROLES = SKIPPED_LAYOUT_ROLES - _S1_LEAF_SKIPPED_ROLES
_S1_SKIPPED_ROLES = (
    SKIPPED_LAYOUT_ROLES | MENU_ROLES | MENU_ROOT_ROLES | {"AXColumn", "AXHeader", "AXStaticText"}
)
_S1_PASSIVE_ACTIONS = frozenset({"AXShowMenu", "AXScrollToVisible"})
_S1_INTERACTIVE_ACTIONS = INTERACTIVE_ACTIONS - _S1_PASSIVE_ACTIONS
_VALID_CHECK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_VALID_METRIC_NAMES = frozenset({"F1", "F2", "D1", "D3", "D4", UI_SUITE_METRIC})

BUILTIN_S1_DYNAMIC_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Standard RFC 4122 UUIDs
    re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    # Ephemeral hex/alphanumeric storage keys (e.g. storage/C822ED1A/reader.pdf)
    re.compile(
        r"(?<=storage/)(?:[0-9a-fA-F]{8,}|(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{8,})(?=[/\s)\],;]|$)",
        re.IGNORECASE,
    ),
    # Long hex digests / generated IDs (>= 16 hex chars)
    re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{16,}(?![0-9a-fA-F])"),
    # Full ISO-8601 timestamps (e.g. 2026-12-05T02:52:40Z)
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"),
)

AUTO_IDENTIFIER_PATTERNS = (
    re.compile(r"^_NS:\d+$"),
    re.compile(r"^_SC_[A-Z0-9_]+$"),
    re.compile(r"^_[A-Z]+:\d+$"),
    re.compile(r"^NS[A-Z][A-Za-z0-9_]*[:\-]\d+$"),
    re.compile(r"^SwiftUI-[A-Za-z0-9_.-]*-\d+$"),
    re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
    re.compile(r"^_NS:.+$"),
    re.compile(r"^_SC_.+$"),
    re.compile(r"^SwiftUI-.+$"),
)

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_SSIM_C1 = (0.01 * 255.0) ** 2
_SSIM_C2 = (0.03 * 255.0) ** 2
_SSIM_WIN_SIZE = 11
_SSIM_SIGMA = 1.5

_LPIPS_MODEL: Any = None
_LPIPS_LOAD_ERROR: str | None = None


# ------------------------------------------------------------------ U2 Config Contract


def default_u2_config() -> dict:
    """Return canonical active v1.0-three-metrics U2 configuration (no VLM)."""
    return {
        "formula_version": U2_FORMULA_VERSION,
        "weights": dict(U2_WEIGHTS),
        "normalization": dict(U2_NORMALIZATION),
        "calibration_status": "active_constants",
        "scoring_owner": "benchmark_harness.ui_scoring",
    }


def normalize_u2_config(raw: dict | None) -> dict:
    """Normalize any Gold U2 config (including legacy v0.5-four-metrics with VLM) to active 3-metric constants."""
    del raw
    return default_u2_config()


def validate_normalization_config(norm_in: Any) -> dict:
    """Strictly validate `normalization` config, compiling every `dynamic_text` regex up front."""
    require(isinstance(norm_in, dict), "normalization 须为 JSON 对象")
    raw_dynamic = norm_in.get("dynamic_text")
    if raw_dynamic is None:
        raw_dynamic = []
    require(isinstance(raw_dynamic, list), "normalization.dynamic_text 须为字符串正则数组")
    cleaned_dynamic: list[str] = []
    for item in raw_dynamic:
        require(isinstance(item, str) and bool(item), "normalization.dynamic_text 条目须为非空正则字符串")
        try:
            re.compile(item)
        except re.error as err:
            require(False, f"normalization.dynamic_text 正则无效（{item!r}）：{err}")
        cleaned_dynamic.append(item)

    raw_ignore = norm_in.get("ignore_identifiers")
    if raw_ignore is None:
        raw_ignore = []
    require(
        isinstance(raw_ignore, list) and all(isinstance(item, str) and bool(item.strip()) for item in raw_ignore),
        "normalization.ignore_identifiers 须为非空字符串数组",
    )
    return {
        "dynamic_text": cleaned_dynamic,
        "ignore_identifiers": list(raw_ignore),
    }


def _validate_ax_tree_for_s1(snapshot: dict) -> list[dict]:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("roots"), list):
        raise HarnessError("AX 证据缺少 roots")
    filtered_roots = [
        root
        for root in snapshot["roots"]
        if not (isinstance(root, dict) and root.get("role") in MENU_ROOT_ROLES)
    ]

    def visit(items: list[Any]) -> None:
        for item in items:
            if not isinstance(item, dict) or not (isinstance(item.get("role"), str) and item["role"].strip()):
                raise HarnessError("AX 节点缺少 role")
            role = item["role"]
            subrole = item.get("subrole")
            # Align validation traversal with extract_s1_assertions pruning:
            # skip menu, system chrome, and leaf layout/column/header subtrees entirely.
            if (
                role in MENU_ROOT_ROLES
                or role in MENU_ROLES
                or subrole in CHROME_SUBROLES
                or role in _S1_LEAF_SKIPPED_ROLES
            ):
                continue
            children = item.get("children", [])
            if not isinstance(children, list):
                raise HarnessError("AX 节点 children 格式无效")
            unreadable = item.get("unreadable")
            unreadable_keys = (
                set(unreadable)
                if isinstance(unreadable, dict)
                else ({"*"} if unreadable else set())
            )
            structural_unreadable = "*" in unreadable_keys or bool(
                unreadable_keys & {"AXRole", "AXChildren"}
            )
            rg = effective_role_group(item, ROLE_GROUPS)
            if rg == "list":
                # S1 uses list presence and direct item count only; do not recurse into list rows/cells.
                if item.get("truncated") or structural_unreadable:
                    raise HarnessError("AX 证据截断或不可读")
                continue
            if role in _S1_LAYOUT_WRAPPER_ROLES:
                # Layout wrappers are not emitted themselves; only check structural integrity and children.
                if item.get("truncated") or structural_unreadable:
                    raise HarnessError("AX 证据截断或不可读")
                visit(children)
                continue
            if item.get("truncated") or unreadable:
                raise HarnessError("AX 证据截断或不可读")
            visit(children)

    visit(filtered_roots)
    return filtered_roots


def _normalize_s1_extract_text(
    value: Any,
    *,
    sorted_tokens: tuple[str, ...],
    dynamic_patterns: list[re.Pattern[str]],
) -> str | None:
    if not isinstance(value, str):
        return None
    text = normalize_text(value)
    if not text:
        return None
    for token in sorted_tokens:
        text = replace_app_name(text, token)
    for pattern in dynamic_patterns:
        text = pattern.sub(DYNAMIC_TOKEN, text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def extract_s1_assertions(
    snapshot: dict,
    *,
    normalization: dict | None = None,
    brand_tokens: Iterable[str] | None = None,
) -> list[dict]:
    """Generate Semantic S1 v2 structure assertions from a Reference B AX snapshot.

    Pure-B standalone extractor:
    - Excludes menu bars, system chrome, layout wrappers, AXColumn/AXHeader, passive AXStaticText,
      and NEVER emits AXIdentifier.
    - Emits unnamed macro surfaces (window, dialog), list presence + per-list item_count
      (without recursing into list rows/cells or digest-collapsing equal-count lists),
      macro-scoped named interactive controls (min_count, enabled only), and unnamed primary
      widgets (text_input, slider, choice_group).
    """
    filtered_roots = _validate_ax_tree_for_s1(snapshot)
    config = normalization if isinstance(normalization, dict) else {}
    dynamic_patterns: list[re.Pattern[str]] = []
    for pattern in config.get("dynamic_text") or ():
        if not pattern:
            continue
        if isinstance(pattern, re.Pattern):
            dynamic_patterns.append(pattern)
        elif isinstance(pattern, str):
            try:
                dynamic_patterns.append(re.compile(pattern))
            except re.error as err:
                raise HarnessError(f"normalization.dynamic_text 正则无效（{pattern!r}）：{err}") from err
        else:
            raise HarnessError("normalization.dynamic_text 条目须为非空正则字符串")
    dynamic_patterns.extend(BUILTIN_S1_DYNAMIC_TEXT_PATTERNS)
    sorted_tokens, _, _ = _split_brand_tokens(brand_tokens)

    window_count = 0
    dialog_count = 0
    list_counts_by_scope: Counter[str | None] = Counter()
    list_items_by_scope: list[tuple[str | None, int]] = []
    named_controls: dict[tuple, dict] = {}
    unnamed_primaries: Counter[tuple[str | None, str]] = Counter()
    total_primaries: Counter[tuple[str | None, str]] = Counter()

    def _scope_ancestor(scope: str | None) -> dict | None:
        return {"role_group": scope} if scope is not None else None

    def visit(node: dict, macro_scope: str | None = None) -> None:
        nonlocal window_count, dialog_count
        role = node["role"]
        subrole = node.get("subrole")
        if (
            role in MENU_ROOT_ROLES
            or role in MENU_ROLES
            or subrole in CHROME_SUBROLES
            or role in _S1_LEAF_SKIPPED_ROLES
        ):
            return

        rg = effective_role_group(node, ROLE_GROUPS)
        children = [child for child in (node.get("children") or []) if isinstance(child, dict)]

        if rg == "dialog":
            dialog_count += 1
            for child in children:
                visit(child, "dialog")
            return

        if rg == "window":
            window_count += 1
            for child in children:
                visit(child, "window")
            return

        if rg == "list":
            list_counts_by_scope[macro_scope] += 1
            list_items_by_scope.append((macro_scope, count_list_items(node)))
            # Do not recurse into list rows/cells for S1 node assertions.
            return

        actions = [str(a) for a in (node.get("actions") or []) if isinstance(a, str)]
        is_interactive = role not in _S1_SKIPPED_ROLES and (
            role in INTERACTIVE_ROLES
            or any(action in _S1_INTERACTIVE_ACTIONS for action in actions)
        )

        if is_interactive:
            title_norm = _normalize_s1_extract_text(
                node.get("title"), sorted_tokens=sorted_tokens, dynamic_patterns=dynamic_patterns
            )
            desc_norm = _normalize_s1_extract_text(
                node.get("description"), sorted_tokens=sorted_tokens, dynamic_patterns=dynamic_patterns
            )
            display_name = title_norm or desc_norm
            label_key = normalize_label(display_name)

            if rg in _S1_UNNAMED_PRIMARY_GROUPS:
                total_primaries[(macro_scope, rg)] += 1
                if label_key is None:
                    unnamed_primaries[(macro_scope, rg)] += 1

            if label_key is not None:
                role_key = ("role_group", rg) if rg in ROLE_GROUPS else ("role", role)
                enabled_val = node["enabled"] if isinstance(node.get("enabled"), bool) else None
                entry_key = (macro_scope, role_key, label_key, enabled_val)
                if entry_key not in named_controls:
                    sel: dict[str, Any] = {role_key[0]: role_key[1], "name": display_name}
                    anc = _scope_ancestor(macro_scope)
                    if anc is not None:
                        sel["ancestor"] = anc
                    attrs = {"enabled": enabled_val} if enabled_val is not None else {}
                    named_controls[entry_key] = {
                        "selector": sel,
                        "min_count": 0,
                        "attributes": attrs,
                    }
                named_controls[entry_key]["min_count"] += 1

        for child in children:
            visit(child, macro_scope)

    for root in filtered_roots:
        visit(root, None)

    assertions: list[dict] = []
    if window_count > 0:
        assertions.append({
            "selector": {"role_group": "window"},
            "min_count": window_count,
            "attributes": {},
        })
    if dialog_count > 0:
        assertions.append({
            "selector": {"role_group": "dialog"},
            "min_count": dialog_count,
            "attributes": {},
        })
    for scope, count in list_counts_by_scope.items():
        sel: dict[str, Any] = {"role_group": "list"}
        anc = _scope_ancestor(scope)
        if anc is not None:
            sel["ancestor"] = anc
        assertions.append({
            "selector": sel,
            "min_count": count,
            "attributes": {},
        })
    for scope, item_count in list_items_by_scope:
        sel = {"role_group": "list"}
        anc = _scope_ancestor(scope)
        if anc is not None:
            sel["ancestor"] = anc
        assertions.append({
            "selector": sel,
            "item_count": item_count,
            "template_limit": 3,
        })
    assertions.extend(named_controls.values())
    for (scope, rg), unnamed_cnt in unnamed_primaries.items():
        if unnamed_cnt <= 0:
            continue
        sel = {"role_group": rg}
        anc = _scope_ancestor(scope)
        if anc is not None:
            sel["ancestor"] = anc
        assertions.append({
            "selector": sel,
            "min_count": total_primaries[(scope, rg)],
            "attributes": {},
        })
    return assertions


structure_assertions = extract_s1_assertions


def _validate_v2_s1_selector(selector: Any, cid: str) -> None:
    require(isinstance(selector, dict), f"UI 检查点 {cid} s1 selector 格式无效")
    require("identifier" not in selector, f"UI 检查点 {cid} v2 S1 selector 不允许包含 identifier")
    if isinstance(selector.get("attributes"), dict):
        require(
            "identifier" not in selector["attributes"],
            f"UI 检查点 {cid} v2 S1 selector.attributes 不允许包含 identifier",
        )
    if "role_group" in selector:
        rg = selector["role_group"]
        require(
            isinstance(rg, str) and rg in ROLE_GROUPS,
            f"UI 检查点 {cid} s1 selector 包含未知 role_group：{rg!r}",
        )
    if "ancestor" in selector and selector["ancestor"] is not None:
        _validate_v2_s1_selector(selector["ancestor"], cid)


def validate_ui_checks_v2(
    ui_doc: dict,
    *,
    gold_dir: Path | str | None = None,
    valid_case_ids: Iterable[str] | None = None,
    normalization: dict | None = None,
) -> dict:
    """Validate v2 `benchmark_gold/ui_checks.json` contract (active `v1.0-three-metrics` only, zero VLM)."""
    require(isinstance(ui_doc, dict), "ui_checks.json 须为 JSON 对象")
    require(ui_doc.get("schema_version") == UI_CHECKS_SCHEMA_VERSION,
            f"ui_checks.json 须为 schema_version={UI_CHECKS_SCHEMA_VERSION}")
    require(ui_doc.get("format") == UI_CHECKS_FORMAT,
            f"ui_checks.json format 须为 {UI_CHECKS_FORMAT!r}")

    if "normalization" in ui_doc and ui_doc["normalization"] is not None:
        validate_normalization_config(ui_doc["normalization"])
    if normalization is not None:
        validate_normalization_config(normalization)

    if "u2" in ui_doc:
        u2 = ui_doc["u2"]
        require(isinstance(u2, dict), "ui_checks.json u2 须为对象")
        version = u2.get("formula_version")
        require(version == U2_FORMULA_VERSION,
                f"不支持的 U2 公式版本：{version!r}；v2 仅支持 {U2_FORMULA_VERSION!r}")
        require("vlm_model_prompt" not in u2, "v1.0-three-metrics 不允许包含 vlm_model_prompt")
        weights = u2.get("weights")
        require(
            isinstance(weights, dict)
            and set(weights) == set(U2_WEIGHTS)
            and all(
                type(value) in {int, float}
                and math.isfinite(value)
                and math.isclose(float(value), U2_WEIGHTS[key], rel_tol=0.0, abs_tol=1e-9)
                for key, value in weights.items()
            ),
            f"{U2_FORMULA_VERSION} 仅支持协议固定 ssim/lpips/psnr 权重 {U2_WEIGHTS}，不支持自定义权重覆盖",
        )
        if "normalization" in u2:
            norm = u2["normalization"]
            require(
                isinstance(norm, dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in norm.items())
                and norm == U2_NORMALIZATION,
                f"{U2_FORMULA_VERSION} 仅支持协议固定 normalization 表达式 {U2_NORMALIZATION}，不支持自定义归一化覆盖",
            )

    checks = ui_doc.get("checks")
    require(isinstance(checks, list), "ui_checks.json checks 须为数组")
    known_cases = set(valid_case_ids) if valid_case_ids is not None else None
    base_dir = Path(gold_dir).expanduser().resolve() if gold_dir is not None else None
    seen_ids: set[str] = set()
    s1_count = 0
    u1_count = 0
    u2_count = 0

    for check in checks:
        require(isinstance(check, dict), "ui_checks.json check 条目须为对象")
        cid = check.get("id")
        require(isinstance(cid, str) and bool(_VALID_CHECK_ID_RE.fullmatch(cid)),
                f"UI 检查点 id 无效：{cid!r}")
        require(cid not in seen_ids, f"重复的 UI 检查点 id：{cid}")
        seen_ids.add(cid)

        case_id = check.get("case_id")
        if case_id is not None:
            require(isinstance(case_id, str) and bool(case_id.strip()), f"UI 检查点 {cid} case_id 无效")
            if known_cases is not None:
                require(case_id in known_cases, f"UI 检查点 {cid} 引用了未知用例：{case_id}")

        metric = check.get("metric")
        if metric is not None:
            require(metric in _VALID_METRIC_NAMES, f"UI 检查点 {cid} metric 无效：{metric!r}")

        if "label" in check and check["label"] is not None:
            require(isinstance(check["label"], str), f"UI 检查点 {cid} label 须为字符串")

        s1 = check.get("s1")
        if s1 is not None:
            require(isinstance(s1, dict), f"UI 检查点 {cid} s1 须为对象")
            s1_status = s1.get("status")
            require(s1_status in {"applicable", "not_applicable"}, f"UI 检查点 {cid} s1.status 无效")
            if "schema_version" in s1:
                require(type(s1["schema_version"]) is int and s1["schema_version"] >= 1,
                        f"UI 检查点 {cid} s1.schema_version 无效")
            if "mode" in s1:
                require(isinstance(s1["mode"], str) and bool(s1["mode"].strip()),
                        f"UI 检查点 {cid} s1.mode 无效")
            if s1_status == "applicable":
                s1_count += 1
                assertions = s1.get("assertions")
                require(isinstance(assertions, list) and all(
                    isinstance(a, dict) and isinstance(a.get("selector"), dict) for a in assertions
                ), f"UI 检查点 {cid} s1.assertions 格式无效")
                require(bool(assertions), f"UI 检查点 {cid} s1 为 applicable 时 assertions 不能为空")
                for assertion in assertions:
                    _validate_v2_s1_selector(assertion["selector"], cid)
                    if isinstance(assertion.get("attributes"), dict):
                        require(
                            "identifier" not in assertion["attributes"],
                            f"UI 检查点 {cid} v2 S1 attributes 不允许包含 identifier",
                        )
                ev = s1.get("evidence")
                if ev is not None:
                    require(isinstance(ev, dict) and isinstance(ev.get("ax"), str) and bool(ev["ax"].strip()),
                            f"UI 检查点 {cid} s1.evidence 无效")
                    if base_dir is not None:
                        ax_path = relative_file(base_dir, ev["ax"])
                        require(ax_path.is_file(), f"UI 检查点 {cid} S1 AX 证据文件缺失：{ev['ax']}")
                        if ev.get("sha256") is not None:
                            require(sha256(ax_path) == ev["sha256"], f"UI 检查点 {cid} S1 AX 摘要不匹配")

        u1 = check.get("u1")
        if u1 is not None:
            require(isinstance(u1, dict), f"UI 检查点 {cid} u1 须为对象")
            u1_status = u1.get("status")
            require(u1_status in {"applicable", "not_applicable"}, f"UI 检查点 {cid} u1.status 无效")
            if u1_status == "applicable":
                u1_count += 1
                win = u1.get("window_ms")
                require(type(win) in {int, float} and math.isfinite(win) and 0 < win <= 120_000,
                        f"UI 检查点 {cid} u1.window_ms 无效")
                obs = u1.get("observed_response_ms")
                if obs is not None:
                    require(type(obs) in {int, float} and math.isfinite(obs) and obs >= 0,
                            f"UI 检查点 {cid} u1.observed_response_ms 无效")
                if "state_changed" in u1 and u1["state_changed"] is not None:
                    require(isinstance(u1["state_changed"], bool), f"UI 检查点 {cid} u1.state_changed 须为布尔值")
                if "state_change_reason" in u1 and u1["state_change_reason"] is not None:
                    require(
                        isinstance(u1["state_change_reason"], str) and bool(u1["state_change_reason"].strip()),
                        f"UI 检查点 {cid} u1.state_change_reason 须为非空字符串",
                    )
                before_ax = u1.get("before_ax")
                if before_ax is not None and base_dir is not None:
                    require(isinstance(before_ax, dict) and isinstance(before_ax.get("path"), str),
                            f"UI 检查点 {cid} u1.before_ax 无效")
                    before_path = relative_file(base_dir, before_ax["path"])
                    require(before_path.is_file(), f"UI 检查点 {cid} U1 before_ax 文件缺失：{before_ax['path']}")
                    if before_ax.get("sha256") is not None:
                        require(sha256(before_path) == before_ax["sha256"],
                                f"UI 检查点 {cid} U1 before_ax 摘要不匹配")

        u2_block = check.get("u2")
        if u2_block is not None:
            require(isinstance(u2_block, dict), f"UI 检查点 {cid} u2 须为对象")
            u2_status = u2_block.get("status")
            require(u2_status in {"applicable", "not_applicable"}, f"UI 检查点 {cid} u2.status 无效")
            if u2_status == "applicable":
                u2_count += 1
                refs = u2_block.get("reference_images")
                require(isinstance(refs, list) and bool(refs),
                        f"UI 检查点 {cid} u2.reference_images 须为非空数组")
                for img in refs:
                    require(isinstance(img, dict) and isinstance(img.get("path"), str) and bool(img["path"].strip()),
                            f"UI 检查点 {cid} u2 参考图条目无效")
                    if base_dir is not None:
                        img_path = relative_file(base_dir, img["path"])
                        require(img_path.is_file(), f"UI 检查点 {cid} U2 参考图缺失：{img['path']}")
                        if img.get("sha256") is not None:
                            require(sha256(img_path) == img["sha256"],
                                    f"UI 检查点 {cid} U2 参考图摘要不匹配")

    return {
        "count": len(checks),
        "s1_count": s1_count,
        "u1_count": u1_count,
        "u2_count": u2_count,
        "u2_formula_version": U2_FORMULA_VERSION,
    }


# ------------------------------------------------------------------ Shared JSON / Path / AX Helpers


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _round_finite(value: Any, ndigits: int = 4) -> float | None:
    fval = _finite_float(value)
    return round(fval, ndigits) if fval is not None else None


def _mean_finite(values: Iterable[Any], ndigits: int = 4) -> float | None:
    nums = [f for f in (_finite_float(v) for v in values) if f is not None]
    if not nums:
        return None
    return round(sum(nums) / len(nums), ndigits)


def _resolve_candidate_path(
    raw: str | Path,
    artifacts_dir: Path | str,
    *,
    case_id: str | None = None,
) -> Path:
    """Resolve a candidate UI capture artifact strictly inside `<artifacts_dir>/cases/<case_id>/ui/`."""
    require(isinstance(raw, (str, Path)) and bool(str(raw).strip()), "候选 UI 证据路径无效")
    raw_str = str(raw)
    require(not Path(raw_str).is_absolute(), f"候选 UI 证据不允许绝对路径：{raw_str}")
    base = Path(artifacts_dir).expanduser().resolve()
    resolved = relative_file(base, raw_str)
    rel_parts = resolved.relative_to(base).parts
    require(
        len(rel_parts) >= 4 and rel_parts[0] == "cases" and rel_parts[2] == "ui",
        f"候选 UI 证据必须位于 cases/<case_id>/ui/ 目录内：{raw_str}",
    )
    if case_id is not None:
        require(
            rel_parts[1] == str(case_id),
            f"候选 UI 证据归属用例不匹配（期望 {case_id}）：{raw_str}",
        )
    return resolved


def _validate_candidate_capture_paths(
    cap: dict,
    artifacts_dir: Path | str,
    *,
    case_id: str | None = None,
) -> bool:
    """Return True iff every file path referenced by a candidate UI capture resolves inside cases/<case_id>/ui/."""
    def _check_ax_ref(ref: Any) -> bool:
        if ref is None:
            return True
        if isinstance(ref, dict):
            if isinstance(ref.get("roots"), list):
                return True
            raw = ref.get("path")
            if raw is None:
                return True
        elif isinstance(ref, (str, Path)):
            raw = ref
        else:
            return True
        try:
            _resolve_candidate_path(raw, artifacts_dir, case_id=case_id)
            return True
        except (HarnessError, OSError, ValueError, TypeError):
            return False

    for key in ("ax", "final_ax", "before_ax"):
        if not _check_ax_ref(cap.get(key)):
            return False
    for sample in cap.get("samples") or ():
        if isinstance(sample, dict) and not _check_ax_ref(sample.get("ax")):
            return False
    raw_imgs = cap.get("images") if cap.get("images") is not None else cap.get("screenshots")
    if isinstance(raw_imgs, (str, Path, dict)):
        raw_imgs = [raw_imgs]
    for item in raw_imgs or ():
        raw_path = _extract_image_path(item)
        if raw_path is None:
            continue
        try:
            _resolve_candidate_path(raw_path, artifacts_dir, case_id=case_id)
        except (HarnessError, OSError, ValueError, TypeError):
            return False
    return True


def _resolve_path(
    raw: str | Path,
    base_dir: Path | str | None,
    *,
    strict_candidate_dir: Path | str | None = None,
    case_id: str | None = None,
) -> Path:
    if strict_candidate_dir is not None:
        return _resolve_candidate_path(raw, strict_candidate_dir, case_id=case_id)
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate.resolve()
    if base_dir is not None:
        base = Path(base_dir).expanduser().resolve()
        joined = (base / candidate).resolve()
        if joined.exists():
            return joined
        # Handle artifacts_dir pointing directly to `<run>/test-evidence` when relative path begins with `test-evidence/`.
        parts = candidate.parts
        if parts and parts[0] == base.name:
            alt = (base.parent / candidate).resolve()
            if alt.exists():
                return alt
        return joined
    return candidate.resolve()


def _load_ax_document(
    ref: Any,
    base_dir: Path | str | None,
    *,
    strict_candidate_dir: Path | str | None = None,
    case_id: str | None = None,
) -> dict | None:
    """Load an AX snapshot from an inline dict, artifact descriptor dict, or file path."""
    if ref is None:
        return None
    if isinstance(ref, dict):
        if isinstance(ref.get("roots"), list):
            return ref
        rel = ref.get("path")
        if isinstance(rel, str) and rel.strip():
            try:
                resolved = _resolve_path(
                    rel,
                    base_dir,
                    strict_candidate_dir=strict_candidate_dir,
                    case_id=case_id,
                )
            except (HarnessError, OSError, ValueError, TypeError):
                return None
            if resolved.is_file():
                try:
                    data = read_json(resolved)
                    return data if isinstance(data, dict) else None
                except (OSError, ValueError):
                    return None
        return None
    if isinstance(ref, (str, Path)) and str(ref).strip():
        try:
            resolved = _resolve_path(
                ref,
                base_dir,
                strict_candidate_dir=strict_candidate_dir,
                case_id=case_id,
            )
        except (HarnessError, OSError, ValueError, TypeError):
            return None
        if resolved.is_file():
            try:
                data = read_json(resolved)
                return data if isinstance(data, dict) else None
            except (OSError, ValueError):
                return None
    return None


def _filter_non_menu_roots(snapshot: dict) -> list[dict]:
    roots = snapshot.get("roots")
    if not isinstance(roots, list):
        return []
    return [
        node for node in roots
        if isinstance(node, dict) and node.get("role") not in MENU_ROOT_ROLES
    ]


def _resolve_dynamic_patterns(
    *,
    dynamic_patterns: Iterable[str | re.Pattern[str]] | None = None,
    normalization: dict | None = None,
) -> tuple[re.Pattern[str], ...]:
    compiled: list[re.Pattern[str]] = []
    if dynamic_patterns is not None:
        for raw in dynamic_patterns:
            if isinstance(raw, re.Pattern):
                compiled.append(raw)
            elif isinstance(raw, str) and raw:
                try:
                    compiled.append(re.compile(raw))
                except re.error:
                    continue
    if normalization is not None:
        compiled.extend(_compile_dynamic_patterns(normalization))
    return tuple(compiled)


def _apply_dynamic_text_to_ax(value: Any, dynamic_patterns: tuple[re.Pattern[str], ...]) -> Any:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in {"title", "description", "value", "help"} and isinstance(item, str):
                text = item
                for rx in dynamic_patterns:
                    text = rx.sub(DYNAMIC_TOKEN, text)
                out[key] = text
            else:
                out[key] = _apply_dynamic_text_to_ax(item, dynamic_patterns)
        return out
    if isinstance(value, list):
        return [_apply_dynamic_text_to_ax(item, dynamic_patterns) for item in value]
    return value


def _ax_semantic_digest(
    snapshot: dict | None,
    *,
    dynamic_patterns: Iterable[str | re.Pattern[str]] | None = None,
    normalization: dict | None = None,
) -> str | None:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("roots"), list):
        return None
    roots = _filter_non_menu_roots(snapshot)
    payload = _without_ax_layout(roots)
    patterns = _resolve_dynamic_patterns(
        dynamic_patterns=dynamic_patterns,
        normalization=normalization,
    )
    if patterns:
        payload = _apply_dynamic_text_to_ax(payload, patterns)
    return digest(payload)


def _sources_digest(sources: dict | None) -> str | None:
    if not isinstance(sources, dict) or not sources:
        return None
    payload = {
        key: {"exists": item.get("exists"), "value": item.get("value")}
        for key, item in sorted(sources.items())
        if isinstance(item, dict)
    }
    return digest(payload) if payload else None


def _replace_brand_token(text: str, token: str) -> str:
    return replace_app_name(text, token)


def _normalize_s1_text(
    value: Any,
    brand_tokens: tuple[str, ...],
    dynamic_patterns: tuple[re.Pattern[str], ...],
) -> Any:
    if not isinstance(value, str):
        return value
    text = normalized(value)
    for token in brand_tokens:
        text = _replace_brand_token(text, token)
    for rx in dynamic_patterns:
        text = rx.sub(DYNAMIC_TOKEN, text)
    text = text.replace("{dynamic}", DYNAMIC_TOKEN)
    return text.strip()


def _split_brand_tokens(
    brand_tokens: Iterable[str] | None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in brand_tokens or ():
        if not isinstance(item, str):
            continue
        token = normalized(item)
        if not token or token in seen:
            continue
        seen.add(token)
        cleaned.append(token)
    sorted_tokens = tuple(sorted(cleaned, key=lambda t: (-len(t), t)))
    bundle_ids = tuple(
        token for token in sorted_tokens if "." in token and " " not in token and len(token) >= 5
    )
    brand_names = tuple(token for token in sorted_tokens if token not in bundle_ids)
    return sorted_tokens, brand_names, bundle_ids


def _matches_brand_or_bundle_identifier(
    ident: str,
    *,
    brand_names: tuple[str, ...],
    bundle_ids: tuple[str, ...],
) -> bool:
    for name in brand_names:
        if len(name) < 2:
            continue
        parts = [re.escape(part) for part in re.split(r"[\s_-]+", name) if part]
        if not parts:
            continue
        expr = r"[\s_-]?".join(parts)
        if len(name) <= 3 and name.isascii():
            rx = re.compile(rf"(?<![A-Za-z0-9]){expr}(?![A-Za-z0-9])", re.I)
        else:
            rx = re.compile(expr, re.I)
        if rx.search(ident):
            return True
    for bid in bundle_ids:
        if re.search(re.escape(bid), ident, re.I):
            return True
    return False


def _is_nonportable_identifier(
    ident: Any,
    *,
    ignore_identifiers: set[str],
    brand_tokens: tuple[str, ...],
) -> bool:
    if not isinstance(ident, str):
        return False
    cleaned = normalized(ident)
    if not cleaned:
        return True
    if cleaned in ignore_identifiers:
        return True
    if any(rx.match(cleaned) for rx in AUTO_IDENTIFIER_PATTERNS):
        return True
    _, brand_names, bundle_ids = _split_brand_tokens(brand_tokens)
    if (brand_names or bundle_ids) and _matches_brand_or_bundle_identifier(
        cleaned,
        brand_names=brand_names,
        bundle_ids=bundle_ids,
    ):
        return True
    return False


def _sanitize_ax_for_s1(
    snapshot: dict,
    *,
    brand_tokens: tuple[str, ...],
    dynamic_patterns: tuple[re.Pattern[str], ...],
) -> dict:
    def transform_node(node: dict) -> dict:
        out = dict(node)
        for field in ("title", "description", "value"):
            if field in out and isinstance(out[field], str):
                out[field] = _normalize_s1_text(out[field], brand_tokens, dynamic_patterns)
        children = out.get("children")
        if isinstance(children, list):
            out["children"] = [transform_node(child) for child in children if isinstance(child, dict)]
        return out

    return {
        **snapshot,
        "roots": [transform_node(root) for root in _filter_non_menu_roots(snapshot)],
    }


def _normalize_s1_selector(
    selector: dict,
    *,
    brand_tokens: tuple[str, ...],
    dynamic_patterns: tuple[re.Pattern[str], ...],
) -> dict:
    out = dict(selector)
    if isinstance(out.get("name"), str):
        out["name"] = _normalize_s1_text(out["name"], brand_tokens, dynamic_patterns)
    if isinstance(out.get("attributes"), dict):
        attrs = {}
        for key, val in out["attributes"].items():
            attrs[key] = (
                _normalize_s1_text(val, brand_tokens, dynamic_patterns)
                if key in {"title", "description", "value"} and isinstance(val, str)
                else val
            )
        out["attributes"] = attrs
    if isinstance(out.get("ancestor"), dict):
        out["ancestor"] = _normalize_s1_selector(
            out["ancestor"],
            brand_tokens=brand_tokens,
            dynamic_patterns=dynamic_patterns,
        )
    return out


def _strip_nonportable_ids_from_selector(
    selector: dict,
    *,
    ignore_identifiers: set[str],
    brand_tokens: tuple[str, ...],
) -> tuple[dict, bool]:
    out = dict(selector)
    changed = False
    if "identifier" in out and _is_nonportable_identifier(
        out["identifier"], ignore_identifiers=ignore_identifiers, brand_tokens=brand_tokens
    ):
        del out["identifier"]
        changed = True
    if isinstance(out.get("ancestor"), dict):
        anc, anc_changed = _strip_nonportable_ids_from_selector(
            out["ancestor"],
            ignore_identifiers=ignore_identifiers,
            brand_tokens=brand_tokens,
        )
        if anc_changed:
            out["ancestor"] = anc
            changed = True
    return out, changed


def _is_menu_bar_selector(selector: Any) -> bool:
    if not isinstance(selector, dict):
        return False
    if selector.get("role_group") == "menu_item":
        return True
    role = selector.get("role")
    if role in _MENU_ALL_ROLES:
        return True
    roles = selector.get("roles")
    if isinstance(roles, list) and roles and set(roles) <= _MENU_ALL_ROLES:
        return True
    ancestor = selector.get("ancestor")
    if isinstance(ancestor, dict) and _is_menu_bar_selector(ancestor):
        return True
    return False


def _extract_app_name_from_path(raw_path: Any) -> str | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    p = Path(raw_path)
    if p.suffix == ".app" and p.stem:
        return p.stem
    return None


def _extract_plist_app_names(raw_path: Any) -> list[str]:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return []
    app_path = Path(raw_path).expanduser()
    plist_path = app_path / "Contents/Info.plist"
    if not (app_path.is_dir() and plist_path.is_file()):
        return []
    try:
        with plist_path.open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return []
    if not isinstance(info, dict):
        return []
    names: list[str] = []
    for key in ("CFBundleDisplayName", "CFBundleName"):
        val = info.get(key)
        if isinstance(val, str) and val.strip():
            names.append(val.strip())
    return names


def _prepare_brand_tokens(
    brand_tokens: Iterable[str] | None,
    candidate_ax: dict | None,
    assertions: list[dict],
) -> tuple[str, ...]:
    tokens: list[str] = []
    if brand_tokens is not None:
        for item in brand_tokens:
            if isinstance(item, str) and item.strip():
                tokens.append(item.strip())
    if isinstance(candidate_ax, dict) and any(
        _selector_uses_app_name(item.get("selector"))
        for item in assertions
        if isinstance(item, dict)
    ):
        for field in ("app_name", "display_name", "bundle_name", "bundle_id"):
            val = candidate_ax.get(field)
            if isinstance(val, str) and val.strip():
                tokens.append(val.strip())
        app_path = candidate_ax.get("app_path")
        inferred = _extract_app_name_from_path(app_path)
        if inferred:
            tokens.append(inferred)
        tokens.extend(_extract_plist_app_names(app_path))
    sorted_tokens, _, _ = _split_brand_tokens(tokens)
    return sorted_tokens


def _compile_dynamic_patterns(normalization: dict | None) -> tuple[re.Pattern[str], ...]:
    if not isinstance(normalization, dict):
        return ()
    compiled: list[re.Pattern[str]] = []
    for raw in normalization.get("dynamic_text") or ():
        if isinstance(raw, str) and raw:
            try:
                compiled.append(re.compile(raw))
            except re.error:
                continue
    return tuple(compiled)


def _compile_s1_dynamic_patterns(normalization: dict | None) -> tuple[re.Pattern[str], ...]:
    return (*_compile_dynamic_patterns(normalization), *BUILTIN_S1_DYNAMIC_TEXT_PATTERNS)


def _node_matches_attributes(node: dict, attributes: dict) -> bool:
    for key, expected in attributes.items():
        if key not in node:
            return False
        if not same(normalized(node.get(key)), normalized(expected)):
            return False
    return True


def _node_matches_attributes_v2(node: dict, attributes: dict) -> bool:
    for key, expected in attributes.items():
        if key == "enabled" and expected is True:
            if node.get("enabled") is False:
                return False
            continue
        if key not in node:
            return False
        if not same(normalized(node.get(key)), normalized(expected)):
            return False
    return True


def _select_s1_nodes(
    sanitized_ax: dict,
    selector: dict,
    groups: dict,
    *,
    ignore_identifiers: set[str],
    brand_tokens: tuple[str, ...],
) -> tuple[list[dict], bool, str | None]:
    try:
        matched = select(sanitized_ax, selector, groups, allow_uncertain_when_matched=True)
    except HarnessError as exc:
        return [], False, str(exc)
    if matched:
        return matched, False, None
    relaxed, stripped = _strip_nonportable_ids_from_selector(
        selector,
        ignore_identifiers=ignore_identifiers,
        brand_tokens=brand_tokens,
    )
    if stripped and relaxed:
        try:
            relaxed_matched = select(sanitized_ax, relaxed, groups, allow_uncertain_when_matched=True)
        except HarnessError as exc:
            return [], True, str(exc)
        return relaxed_matched, True, None
    return [], False, None


# ------------------------------------------------------------------ S1 Scoring


def score_s1_checkpoint(
    gold_s1: dict,
    candidate_ax: dict | None,
    *,
    capture_status: str = "ok",
    role_equivalence: dict | None = None,
    normalization: dict | None = None,
    brand_tokens: Iterable[str] | None = None,
) -> dict:
    """Evaluate S1 semantic structure assertions for a single checkpoint."""
    if not isinstance(gold_s1, dict) or gold_s1.get("status") == "not_applicable":
        return {
            "status": "not_applicable",
            "reason": (gold_s1 or {}).get("reason", "ax_not_selected"),
            "score": None,
            "passed": None,
            "total_assertions": 0,
            "matched_assertions": 0,
            "failures": [],
        }

    raw_assertions = list(gold_s1.get("assertions") or [])
    if not raw_assertions:
        return {
            "status": "invalid",
            "reason": "empty_s1_assertions",
            "score": 0.0,
            "passed": False,
            "total_assertions": 0,
            "matched_assertions": 0,
            "failures": [],
        }
    if capture_status == "missing":
        return {
            "status": "invalid",
            "reason": "unreached_checkpoint",
            "unreached": True,
            "score": None,
            "passed": False,
            "total_assertions": len(raw_assertions),
            "matched_assertions": 0,
            "failures": [],
        }
    if (
        capture_status != "ok"
        or candidate_ax is None
        or not isinstance(candidate_ax, dict)
        or not isinstance(candidate_ax.get("roots"), list)
    ):
        return {
            "status": "invalid",
            "reason": "missing_or_unstable_ax",
            "score": 0.0,
            "passed": False,
            "total_assertions": len(raw_assertions),
            "matched_assertions": 0,
            "failures": [],
        }

    groups = role_equivalence if isinstance(role_equivalence, dict) and role_equivalence else ROLE_GROUPS
    ignore_ids = {
        normalized(item)
        for item in ((normalization or {}).get("ignore_identifiers") or ())
        if isinstance(item, str) and normalized(item)
    }
    dynamic_patterns = _compile_s1_dynamic_patterns(normalization)
    effective_brands = _prepare_brand_tokens(brand_tokens, candidate_ax, raw_assertions)
    sanitized_ax = _sanitize_ax_for_s1(
        candidate_ax,
        brand_tokens=effective_brands,
        dynamic_patterns=dynamic_patterns,
    )

    explicit_v2 = gold_s1.get("schema_version", 1) >= 2

    # Filter legacy AXMenuBar assertions cleanly (candidate AXMenuBar roots are filtered out).
    # Each entry: (assertion, norm_selector, kind) where kind in {"node", "legacy_list", "v2_list"}
    active_assertions: list[tuple[dict, dict, str]] = []
    for assertion in raw_assertions:
        if not isinstance(assertion, dict):
            continue
        selector = assertion.get("selector")
        if not isinstance(selector, dict) or _is_menu_bar_selector(selector):
            continue
        norm_selector = _normalize_s1_selector(
            selector,
            brand_tokens=effective_brands,
            dynamic_patterns=dynamic_patterns,
        )
        if "item_count" in assertion:
            kind = "v2_list"
        elif "child_count" in assertion:
            kind = "legacy_list"
        else:
            kind = "node"
        active_assertions.append((assertion, norm_selector, kind))

    use_v2_scoring = explicit_v2 or (
        bool(active_assertions)
        and all(
            kind == "v2_list" or (kind == "node" and "min_count" in assertion)
            for assertion, _, kind in active_assertions
        )
    )

    # Count sibling assertions sharing the same normalized selector (separately for node vs legacy list).
    node_selector_counts = Counter(
        digest(norm_sel) for _, norm_sel, kind in active_assertions if kind == "node"
    )
    list_selector_counts = Counter(
        digest(norm_sel) for _, norm_sel, kind in active_assertions if kind == "legacy_list"
    )

    total = len(active_assertions)
    if total == 0:
        return {
            "status": "not_applicable",
            "reason": "no_active_s1_assertions",
            "score": None,
            "passed": None,
            "total_assertions": 0,
            "matched_assertions": 0,
            "failures": [],
        }
    matched_count = 0
    failures: list[dict] = []

    # Group v2 item_count assertions by normalized selector for monotonic multiset matching.
    v2_list_groups: dict[str, list[tuple[dict, dict]]] = {}
    for assertion, norm_selector, kind in active_assertions:
        if kind == "v2_list":
            sel_key = digest(norm_selector)
            v2_list_groups.setdefault(sel_key, []).append((assertion, norm_selector))

    for _sel_key, group_entries in v2_list_groups.items():
        first_assertion, norm_selector = group_entries[0]
        matched_nodes, _relaxed, select_error = _select_s1_nodes(
            sanitized_ax,
            norm_selector,
            groups,
            ignore_identifiers=ignore_ids,
            brand_tokens=effective_brands,
        )
        if select_error is not None:
            for assertion, _ in group_entries:
                if len(failures) < _S1_FAILURE_LIMIT:
                    failures.append({
                        "kind": "list",
                        "selector": assertion["selector"],
                        "reason": "ax_select_error",
                        "error": select_error,
                    })
            continue

        actual_counts = [count_list_items(node) for node in matched_nodes]
        actual_counter = Counter(actual_counts)
        expected_counter = Counter(int(assertion["item_count"]) for assertion, _ in group_entries)
        sample_by_count: dict[int, dict] = {}
        for assertion, _ in group_entries:
            sample_by_count.setdefault(int(assertion["item_count"]), assertion)

        for expected_items, expected_occ in expected_counter.items():
            hits = min(expected_occ, actual_counter.get(expected_items, 0))
            matched_count += hits
            misses = expected_occ - hits
            if misses > 0:
                ref_assertion = sample_by_count[expected_items]
                fail_reason = "list_not_found" if not matched_nodes else "list_item_count_mismatch"
                for _ in range(misses):
                    if len(failures) >= _S1_FAILURE_LIMIT:
                        break
                    failures.append({
                        "kind": "list",
                        "selector": ref_assertion["selector"],
                        "expected_item_count": expected_items,
                        "actual_item_counts": actual_counts,
                        "template_limit": ref_assertion.get("template_limit", 3),
                        "reason": fail_reason,
                    })

    for assertion, norm_selector, kind in active_assertions:
        if kind == "v2_list":
            continue
        sel_key = digest(norm_selector)
        matched_nodes, relaxed, select_error = _select_s1_nodes(
            sanitized_ax,
            norm_selector,
            groups,
            ignore_identifiers=ignore_ids,
            brand_tokens=effective_brands,
        )

        if select_error is not None:
            if len(failures) < _S1_FAILURE_LIMIT:
                failures.append({
                    "kind": "list" if kind == "legacy_list" else "node",
                    "selector": assertion["selector"],
                    "reason": "ax_select_error",
                    "error": select_error,
                })
            continue

        if kind == "legacy_list":
            expected_children = int(assertion["child_count"])
            actual_counts = [len(node.get("children", [])) for node in matched_nodes]
            sibling_lists = list_selector_counts[sel_key]
            if not matched_nodes:
                ok = False
                fail_reason = "list_not_found"
            elif sibling_lists > 1 or relaxed:
                ok = expected_children in actual_counts
                fail_reason = "list_child_count_mismatch"
            else:
                ok = all(count == expected_children for count in actual_counts)
                fail_reason = "list_child_count_mismatch"
            if ok:
                matched_count += 1
            elif len(failures) < _S1_FAILURE_LIMIT:
                failures.append({
                    "kind": "list",
                    "selector": assertion["selector"],
                    "expected_child_count": expected_children,
                    "actual_child_counts": actual_counts,
                    "template_limit": assertion.get("template_limit", 3),
                    "reason": fail_reason,
                })
            continue

        assertion_is_v2 = explicit_v2 or ("min_count" in assertion)
        attributes = assertion.get("attributes") or {}
        actual_count = len(matched_nodes)

        if assertion_is_v2:
            min_count = int(assertion.get("min_count", assertion.get("expected_count", 1)))
            count_ok = (actual_count == 0) if min_count == 0 else (actual_count >= min_count)
            attr_matched = (
                [node for node in matched_nodes if _node_matches_attributes_v2(node, attributes)]
                if attributes
                else matched_nodes
            )
            attrs_ok = True if (not attributes or min_count == 0) else (len(attr_matched) >= min_count)
            if count_ok and attrs_ok:
                matched_count += 1
            elif len(failures) < _S1_FAILURE_LIMIT:
                fail_reason = "count_mismatch" if not count_ok else "attribute_mismatch"
                failures.append({
                    "kind": "node",
                    "selector": assertion["selector"],
                    "min_count": min_count,
                    "actual_count": actual_count,
                    "expected_attributes": attributes,
                    "attribute_matched_count": len(attr_matched),
                    "reason": fail_reason,
                })
            continue

        expected_count = int(assertion.get("expected_count", 1))
        sibling_nodes = node_selector_counts[sel_key]
        count_ok = (
            actual_count == expected_count
            if not relaxed
            else (actual_count == 0 if expected_count == 0 else actual_count >= expected_count)
        )
        attr_matched = (
            [node for node in matched_nodes if _node_matches_attributes(node, attributes)]
            if attributes
            else matched_nodes
        )
        if not attributes or expected_count == 0:
            attrs_ok = True
        elif sibling_nodes > 1:
            attrs_ok = len(attr_matched) >= 1
        elif relaxed:
            attrs_ok = len(attr_matched) >= expected_count
        else:
            attrs_ok = len(attr_matched) == expected_count

        if count_ok and attrs_ok:
            matched_count += 1
        elif len(failures) < _S1_FAILURE_LIMIT:
            fail_reason = "count_mismatch" if not count_ok else "attribute_mismatch"
            failures.append({
                "kind": "node",
                "selector": assertion["selector"],
                "expected_count": expected_count,
                "actual_count": actual_count,
                "expected_attributes": attributes,
                "attribute_matched_count": len(attr_matched),
                "reason": fail_reason,
            })

    score = round(matched_count / total, 4)
    if use_v2_scoring:
        passed = score >= S1_PASS_THRESHOLD
        return {
            "status": "passed" if passed else "failed",
            "reason": None,
            "score": score,
            "passed": passed,
            "pass_threshold": S1_PASS_THRESHOLD,
            "schema_version": 2,
            "total_assertions": total,
            "matched_assertions": matched_count,
            "failures": failures,
        }
    passed = matched_count == total
    return {
        "status": "passed" if passed else "failed",
        "reason": None,
        "score": score,
        "passed": passed,
        "total_assertions": total,
        "matched_assertions": matched_count,
        "failures": failures,
    }


# ------------------------------------------------------------------ U1 Scoring


def _sample_signature(
    sample: dict,
    *,
    artifacts_dir: Path | str | None,
    ax_cache: dict[tuple[str | None, str | None], str | None],
    strict_candidate_dir: Path | str | None = None,
    case_id: str | None = None,
    dynamic_patterns: tuple[re.Pattern[str], ...] = (),
) -> str | None:
    if not isinstance(sample, dict):
        return None
    ax_part = None
    ax_ref = sample.get("ax")
    if isinstance(ax_ref, dict):
        if isinstance(ax_ref.get("roots"), list):
            ax_part = _ax_semantic_digest(ax_ref, dynamic_patterns=dynamic_patterns)
        else:
            cache_key = (ax_ref.get("path"), ax_ref.get("sha256"))
            if cache_key not in ax_cache:
                loaded = _load_ax_document(
                    ax_ref,
                    artifacts_dir,
                    strict_candidate_dir=strict_candidate_dir,
                    case_id=case_id,
                )
                ax_cache[cache_key] = (
                    _ax_semantic_digest(loaded, dynamic_patterns=dynamic_patterns)
                    if loaded is not None
                    else ax_ref.get("sha256")
                )
            ax_part = ax_cache[cache_key]
    src_part = _sources_digest(sample.get("sources"))
    if ax_part is None and src_part is None:
        return None
    return digest({"ax": ax_part, "sources": src_part})


def _samples_oscillated(sigs: list[str]) -> bool:
    """Return True if observation revisited an earlier state after transitioning away from it."""
    if len(sigs) < 3:
        return False
    seen: set[str] = set()
    prev: str | None = None
    for sig in sigs:
        if sig != prev:
            if sig in seen:
                return True
            seen.add(sig)
            prev = sig
    return False


def _extract_candidate_response_ms(
    candidate_cp: dict,
    sample_sigs: list[tuple[float | None, str | None]],
) -> float | None:
    """Find earliest sample in the final settled tail, falling back to checkpoint duration_ms."""
    valid_sigs = [(t, s) for t, s in sample_sigs if s is not None]
    if valid_sigs:
        final_sig = valid_sigs[-1][1]
        settled_idx = len(valid_sigs) - 1
        while settled_idx > 0 and valid_sigs[settled_idx - 1][1] == final_sig:
            settled_idx -= 1
        settled_ms = valid_sigs[settled_idx][0]
        if settled_ms is not None and settled_ms >= 0:
            return settled_ms
    elif sample_sigs:
        first_ms = sample_sigs[0][0]
        if first_ms is not None and first_ms >= 0:
            return first_ms
    dur = _finite_float(candidate_cp.get("duration_ms"))
    if dur is not None and dur >= 0:
        return dur
    return None


def _predicates_passed(candidate_cp: dict) -> bool:
    status = candidate_cp.get("business_predicates")
    if isinstance(status, str):
        return status == "passed"
    results = candidate_cp.get("results")
    if isinstance(results, dict) and results:
        return all(
            isinstance(item, dict) and item.get("status") == "passed"
            for item in results.values()
        )
    predicates = candidate_cp.get("predicates")
    if isinstance(predicates, dict) and predicates:
        return all(
            (item.get("status") == "passed" if isinstance(item, dict) else bool(item))
            for item in predicates.values()
        )
    if isinstance(predicates, list) and predicates:
        return all(
            (item.get("status") == "passed" if isinstance(item, dict) else bool(item))
            for item in predicates
        )
    return True


def _has_post_action_observation(candidate_cp: dict, candidate_final_ax: dict | None) -> bool:
    if candidate_final_ax is not None:
        return True
    if candidate_cp.get("final_ax") is not None:
        return True
    if candidate_cp.get("samples"):
        return True
    if candidate_cp.get("sources"):
        return True
    if candidate_cp.get("images"):
        return True
    return False


def _gold_state_changed(
    gold_u1: dict,
    gold_cp: dict | None,
    prev_gold_cp: dict | None,
    gold_dir: Path | str | None,
    capture_method: str,
    *,
    dynamic_patterns: tuple[re.Pattern[str], ...] = (),
) -> bool | None:
    if isinstance(gold_u1.get("state_changed"), bool):
        return gold_u1["state_changed"]
    evidence = (gold_cp or {}).get("evidence") or ((gold_cp or {}).get("s1") or {}).get("evidence") or {}
    prev_evidence = (prev_gold_cp or {}).get("evidence") or ((prev_gold_cp or {}).get("s1") or {}).get("evidence") or {}

    if capture_method == "before_after_ax":
        before_ref = gold_u1.get("before_ax")
        after_ref = evidence.get("ax")
        if before_ref is not None and after_ref is not None:
            before_doc = _load_ax_document(before_ref, gold_dir)
            after_doc = _load_ax_document(after_ref, gold_dir)
            if before_doc is not None and after_doc is not None:
                return _ax_semantic_digest(before_doc, dynamic_patterns=dynamic_patterns) != _ax_semantic_digest(
                    after_doc, dynamic_patterns=dynamic_patterns
                )
            before_sha = before_ref.get("sha256") if isinstance(before_ref, dict) else None
            after_sha = evidence.get("sha256")
            if isinstance(before_sha, str) and isinstance(after_sha, str):
                return before_sha != after_sha
        if isinstance(prev_gold_cp, dict) and isinstance(gold_cp, dict):
            prev_ax_ref = prev_evidence.get("ax")
            if prev_ax_ref is not None and after_ref is not None:
                prev_doc = _load_ax_document(prev_ax_ref, gold_dir)
                after_doc = _load_ax_document(after_ref, gold_dir)
                if prev_doc is not None and after_doc is not None:
                    return _ax_semantic_digest(prev_doc, dynamic_patterns=dynamic_patterns) != _ax_semantic_digest(
                        after_doc, dynamic_patterns=dynamic_patterns
                    )
                prev_sha = prev_evidence.get("sha256")
                after_sha = evidence.get("sha256")
                if isinstance(prev_sha, str) and isinstance(after_sha, str):
                    return prev_sha != after_sha
            prev_sig = prev_gold_cp.get("state_signature")
            curr_sig = gold_cp.get("state_signature")
            if isinstance(prev_sig, str) and isinstance(curr_sig, str):
                return prev_sig != curr_sig
            prev_state_id = prev_gold_cp.get("state_id")
            curr_state_id = gold_cp.get("state_id")
            if isinstance(prev_state_id, str) and isinstance(curr_state_id, str):
                return prev_state_id != curr_state_id
        return None

    if isinstance(prev_gold_cp, dict) and isinstance(gold_cp, dict):
        prev_src_dig = _sources_digest(prev_evidence.get("sources"))
        curr_src_dig = _sources_digest(evidence.get("sources"))
        if prev_src_dig is not None and curr_src_dig is not None:
            return prev_src_dig != curr_src_dig
        prev_sig = prev_gold_cp.get("state_signature")
        curr_sig = gold_cp.get("state_signature")
        if isinstance(prev_sig, str) and isinstance(curr_sig, str):
            return prev_sig != curr_sig
        prev_state_id = prev_gold_cp.get("state_id")
        curr_state_id = gold_cp.get("state_id")
        if isinstance(prev_state_id, str) and isinstance(curr_state_id, str):
            return prev_state_id != curr_state_id
    return None


def score_u1_checkpoint(
    gold_u1: dict,
    candidate_cp: dict | None,
    *,
    artifacts_dir: Path | str | None = None,
    gold_cp: dict | None = None,
    prev_gold_cp: dict | None = None,
    gold_dir: Path | str | None = None,
    prev_candidate_ax: dict | None = None,
    prev_candidate_sources: dict | None = None,
    candidate_before_ax: dict | None = None,
    candidate_final_ax: dict | None = None,
    strict_candidate_dir: Path | str | None = None,
    case_id: str | None = None,
    normalization: dict | None = None,
    dynamic_patterns: Iterable[str | re.Pattern[str]] | None = None,
    allow_predicate_fallback: bool | None = None,
) -> dict:
    """Evaluate U1 interaction feedback (timeliness, transition, stability; transient not_measured)."""
    if not isinstance(gold_u1, dict) or gold_u1.get("status") == "not_applicable":
        return {
            "status": "not_applicable",
            "reason": (gold_u1 or {}).get("reason", "prefix_checkpoint"),
            "score": None,
            "passed": None,
            "transient": "not_measured",
        }
    if (
        "status" not in gold_u1
        and gold_u1.get("action_id") is None
        and isinstance(candidate_cp, dict)
        and candidate_cp.get("role") == "prefix"
        and candidate_cp.get("after_action") is None
    ):
        return {
            "status": "not_applicable",
            "reason": "prefix_checkpoint",
            "score": None,
            "passed": None,
            "transient": "not_measured",
        }

    window_ms = _finite_float(gold_u1.get("window_ms"))
    if window_ms is None and isinstance(candidate_cp, dict):
        window_ms = _finite_float(candidate_cp.get("window_ms"))
    gold_response_ms = _finite_float(gold_u1.get("observed_response_ms"))
    capture_method = gold_u1.get("capture_method")

    if not isinstance(candidate_cp, dict) or str(candidate_cp.get("capture_status", "ok")) == "missing":
        return {
            "status": "invalid",
            "reason": "unreached_checkpoint",
            "unreached": True,
            "score": None,
            "passed": False,
            "transient": "not_measured",
            "window_ms": window_ms,
            "observed_response_ms_gold": gold_response_ms,
            "observed_response_ms_candidate": None,
            "components": {
                "timeliness": {
                    "score": None,
                    "passed": False,
                    "within_window": False,
                    "response_ms": None,
                    "window_ms": window_ms,
                },
                "transition": {
                    "score": None,
                    "passed": False,
                    "capture_method": capture_method,
                    "gold_changed": None,
                    "candidate_changed": None,
                    "reason": "unreached_checkpoint",
                },
                "stability": {
                    "score": None,
                    "passed": False,
                    "capture_status": "missing",
                    "visual_retries": 0,
                    "oscillated": False,
                },
            },
        }

    capture_status = str(candidate_cp.get("capture_status", "ok"))
    capture_ok = capture_status == "ok"
    samples = [item for item in (candidate_cp.get("samples") or []) if isinstance(item, dict)]

    if capture_method is None:
        channels = candidate_cp.get("selected_channels") or (gold_cp or {}).get("selected_channels") or []
        capture_method = "before_after_ax" if "ax" in channels else "public_state_samples"

    resolved_dynamic_patterns = _resolve_dynamic_patterns(
        dynamic_patterns=dynamic_patterns,
        normalization=normalization,
    )
    ax_cache: dict[tuple[str | None, str | None], str | None] = {}
    sample_sigs: list[tuple[float | None, str | None]] = []
    for sample in samples:
        elapsed = _finite_float(sample.get("elapsed_ms"))
        sig = _sample_signature(
            sample,
            artifacts_dir=artifacts_dir,
            ax_cache=ax_cache,
            strict_candidate_dir=strict_candidate_dir,
            case_id=case_id,
            dynamic_patterns=resolved_dynamic_patterns,
        )
        sample_sigs.append((elapsed, sig))

    # 1. Timeliness
    c_response_ms = _extract_candidate_response_ms(candidate_cp, sample_sigs)
    within_window = bool(
        capture_ok
        and c_response_ms is not None
        and window_ms is not None
        and window_ms > 0
        and c_response_ms <= window_ms
    )
    if not capture_ok or c_response_ms is None or window_ms is None or window_ms <= 0:
        t_pass = False
        t_score = 0.0
    elif c_response_ms <= window_ms:
        t_pass = True
        t_score = 1.0
    else:
        t_pass = False
        t_score = max(0.0, min(1.0, round(window_ms / c_response_ms, 4)))

    # 2. Transition
    b_changed = _gold_state_changed(
        gold_u1,
        gold_cp,
        prev_gold_cp,
        gold_dir,
        capture_method,
        dynamic_patterns=resolved_dynamic_patterns,
    )

    resolved_before_ax = _load_ax_document(
        candidate_before_ax if candidate_before_ax is not None else candidate_cp.get("before_ax"),
        artifacts_dir,
        strict_candidate_dir=strict_candidate_dir,
        case_id=case_id,
    )
    if resolved_before_ax is None:
        resolved_before_ax = _load_ax_document(
            prev_candidate_ax,
            artifacts_dir,
            strict_candidate_dir=strict_candidate_dir,
            case_id=case_id,
        )

    resolved_final_ax = _load_ax_document(
        candidate_final_ax if candidate_final_ax is not None else candidate_cp.get("final_ax"),
        artifacts_dir,
        strict_candidate_dir=strict_candidate_dir,
        case_id=case_id,
    )
    if resolved_final_ax is None and samples:
        resolved_final_ax = _load_ax_document(
            samples[-1].get("ax"),
            artifacts_dir,
            strict_candidate_dir=strict_candidate_dir,
            case_id=case_id,
        )

    final_sources = None
    if samples and isinstance(samples[-1].get("sources"), dict) and samples[-1]["sources"]:
        final_sources = samples[-1]["sources"]
    elif isinstance(candidate_cp.get("sources"), dict) and candidate_cp["sources"]:
        final_sources = candidate_cp["sources"]
    before_sources = (
        prev_candidate_sources
        if isinstance(prev_candidate_sources, dict) and prev_candidate_sources
        else (candidate_cp.get("before_sources") if isinstance(candidate_cp.get("before_sources"), dict) else None)
    )

    explicit_c_changed = candidate_cp.get("state_changed")
    explicit_flag = explicit_c_changed if isinstance(explicit_c_changed, bool) else None
    raw_change_reason = candidate_cp.get("state_change_reason")
    non_ax_change_reason = (
        raw_change_reason.strip()
        if isinstance(raw_change_reason, str) and raw_change_reason.strip()
        else None
    )
    if non_ax_change_reason is None and isinstance(gold_u1.get("state_change_reason"), str):
        gold_reason = gold_u1["state_change_reason"].strip()
        if gold_reason:
            non_ax_change_reason = gold_reason

    if allow_predicate_fallback is None:
        owner_metric = None
        if isinstance(gold_cp, dict) and gold_cp.get("metric") is not None:
            owner_metric = gold_cp.get("metric")
        elif candidate_cp.get("metric") is not None:
            owner_metric = candidate_cp.get("metric")
        allow_predicate_fallback = (
            str(owner_metric) != UI_SUITE_METRIC if owner_metric is not None else True
        )

    c_changed: bool | None = None
    ax_changed: bool | None = None
    flag_contradicted_snapshot = False
    used_non_ax_reason = False

    if capture_method == "public_state_samples":
        before_src_dig = _sources_digest(before_sources)
        final_src_dig = _sources_digest(final_sources)
        if explicit_flag is False:
            c_changed = False
        elif before_src_dig is not None and final_src_dig is not None:
            src_changed = before_src_dig != final_src_dig
            if explicit_flag is True and src_changed is False:
                if non_ax_change_reason is not None:
                    c_changed = True
                    used_non_ax_reason = True
                else:
                    c_changed = False
                    flag_contradicted_snapshot = True
            else:
                c_changed = src_changed
        else:
            src_sigs = [_sources_digest(s.get("sources")) for s in samples]
            src_sigs = [s for s in src_sigs if s is not None]
            if len(src_sigs) >= 2 and src_sigs[0] != src_sigs[-1]:
                c_changed = True
            elif explicit_flag is True:
                if allow_predicate_fallback:
                    c_changed = True
                elif non_ax_change_reason is not None:
                    c_changed = True
                    used_non_ax_reason = True
    else:
        before_ax_dig = _ax_semantic_digest(resolved_before_ax, dynamic_patterns=resolved_dynamic_patterns)
        final_ax_dig = _ax_semantic_digest(resolved_final_ax, dynamic_patterns=resolved_dynamic_patterns)
        if before_ax_dig is not None and final_ax_dig is not None:
            ax_changed = before_ax_dig != final_ax_dig
        else:
            # Fallback to sha256 metadata if AX JSON files aren't materialized on disk.
            before_meta = candidate_before_ax or candidate_cp.get("before_ax") or prev_candidate_ax
            final_meta = candidate_final_ax or candidate_cp.get("final_ax")
            b_sha = before_meta.get("sha256") if isinstance(before_meta, dict) else None
            f_sha = final_meta.get("sha256") if isinstance(final_meta, dict) else None
            if isinstance(b_sha, str) and isinstance(f_sha, str):
                ax_changed = b_sha != f_sha

        if explicit_flag is False:
            c_changed = False
        elif ax_changed is not None:
            if explicit_flag is True and ax_changed is False:
                # Do NOT let hardcoded state_changed=True blindly bypass identical before/final AX snapshots
                # unless corroborated by public-state sources or an explicit non-AX state_change_reason.
                before_src_dig = _sources_digest(before_sources)
                final_src_dig = _sources_digest(final_sources)
                if before_src_dig is not None and final_src_dig is not None and before_src_dig != final_src_dig:
                    c_changed = True
                elif non_ax_change_reason is not None:
                    c_changed = True
                    used_non_ax_reason = True
                else:
                    c_changed = False
                    flag_contradicted_snapshot = True
            else:
                c_changed = ax_changed
        else:
            non_null_sigs = [sig for _, sig in sample_sigs if sig is not None]
            if len(non_null_sigs) >= 2 and non_null_sigs[0] != non_null_sigs[-1]:
                c_changed = True
            elif before_sources is not None and final_sources is not None:
                before_src_dig = _sources_digest(before_sources)
                final_src_dig = _sources_digest(final_sources)
                if before_src_dig is not None and final_src_dig is not None:
                    src_changed = before_src_dig != final_src_dig
                    if explicit_flag is True and src_changed is False:
                        if non_ax_change_reason is not None:
                            c_changed = True
                            used_non_ax_reason = True
                        else:
                            c_changed = False
                            flag_contradicted_snapshot = True
                    else:
                        c_changed = src_changed
            if c_changed is None and explicit_flag is True:
                if allow_predicate_fallback:
                    # Legacy business checkpoint: missing before_ax or final_ax honors state_changed=True.
                    c_changed = True
                elif non_ax_change_reason is not None:
                    c_changed = True
                    used_non_ax_reason = True

    if not capture_ok:
        tr_pass = False
        tr_score = 0.0
        tr_reason = "capture_not_ok"
    elif b_changed is False and c_changed is not None:
        tr_pass = not c_changed
        tr_score = 1.0 if tr_pass else 0.0
        tr_reason = "matched_no_change" if tr_pass else "unexpected_state_change"
    elif c_changed is True:
        tr_pass = True
        tr_score = 1.0
        tr_reason = "explicit_non_ax_state_change" if used_non_ax_reason else "observed_transition"
    elif c_changed is False:
        tr_pass = False
        tr_score = 0.0
        if flag_contradicted_snapshot:
            tr_reason = (
                "state_changed_unverified_identical_ax"
                if capture_method != "public_state_samples" and ax_changed is not None
                else "state_changed_unverified_identical_state"
            )
        else:
            tr_reason = "no_observed_transition"
    else:
        # Pre-action snapshot unavailable:
        # - Legacy business checkpoints (F1..D4) fall back to business_predicates + observation.
        # - Independent UI suite checkpoints (metric == "UI") require real AX/public-state diff or
        #   explicit state_change_reason and do NOT infer transition from business_predicates.
        if not allow_predicate_fallback:
            tr_pass = False
            tr_score = 0.0
            tr_reason = "pre_action_unavailable_unverified_transition"
        else:
            has_obs = _has_post_action_observation(candidate_cp, resolved_final_ax)
            preds_ok = _predicates_passed(candidate_cp)
            tr_pass = bool(has_obs and preds_ok)
            tr_score = 1.0 if tr_pass else 0.0
            tr_reason = (
                "pre_action_unavailable_predicates_passed"
                if tr_pass
                else "pre_action_unavailable_missing_observation_or_failed_predicates"
            )

    # 3. Stability
    retries = int(candidate_cp.get("visual_retries") or 0)
    non_null_sigs = [sig for _, sig in sample_sigs if sig is not None]
    oscillated = _samples_oscillated(non_null_sigs)
    st_pass = bool(capture_ok and retries == 0 and not oscillated)
    if not capture_ok or oscillated:
        st_score = 0.0
    elif retries == 0:
        st_score = 1.0
    else:
        st_score = round(1.0 / (1.0 + retries), 4)

    score = round((t_score + tr_score + st_score) / 3.0, 4)
    passed = bool(capture_ok and t_pass and tr_pass and st_pass)
    status = "invalid" if not capture_ok else ("passed" if passed else "failed")

    return {
        "status": status,
        "score": score,
        "passed": passed,
        "transient": "not_measured",
        "window_ms": window_ms,
        "observed_response_ms_gold": gold_response_ms,
        "observed_response_ms_candidate": _round_finite(c_response_ms, 2),
        "components": {
            "timeliness": {
                "score": t_score,
                "passed": t_pass,
                "within_window": within_window,
                "response_ms": _round_finite(c_response_ms, 2),
                "window_ms": window_ms,
            },
            "transition": {
                "score": tr_score,
                "passed": tr_pass,
                "capture_method": capture_method,
                "gold_changed": b_changed,
                "candidate_changed": c_changed,
                "reason": tr_reason,
                **(
                    {"state_change_reason": non_ax_change_reason}
                    if used_non_ax_reason and non_ax_change_reason
                    else {}
                ),
            },
            "stability": {
                "score": st_score,
                "passed": st_pass,
                "capture_status": capture_status,
                "visual_retries": retries,
                "oscillated": oscillated,
            },
        },
    }


# ------------------------------------------------------------------ Image Helpers (NumPy/PIL + Pure Python)


def _try_import_numpy():
    try:
        import numpy as np  # type: ignore[import-not-found]
        return np
    except ImportError:
        return None


def _try_import_pil_image():
    try:
        from PIL import Image  # type: ignore[import-not-found]
        return Image
    except ImportError:
        return None


def _is_numpy_array(obj: Any) -> bool:
    return hasattr(obj, "shape") and hasattr(obj, "dtype") and hasattr(obj, "ndim")


def _over_white(r: int, g: int, b: int, a: int) -> tuple[int, int, int]:
    if a == 255:
        return (r, g, b)
    inv = 255 - a
    return (
        (r * a + 255 * inv + 127) // 255,
        (g * a + 255 * inv + 127) // 255,
        (b * a + 255 * inv + 127) // 255,
    )


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_png(raw: bytes, height: int, stride: int, bpp: int) -> list[bytearray]:
    rows: list[bytearray] = []
    prev = bytearray(stride)
    pos = 0
    for _ in range(height):
        if pos + 1 + stride > len(raw):
            raise ValueError("PNG image data truncated")
        ftype = raw[pos]
        line = bytearray(raw[pos + 1 : pos + 1 + stride])
        pos += 1 + stride
        if ftype == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], upleft)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"Unsupported PNG filter type: {ftype}")
        rows.append(line)
        prev = line
    return rows


def _extract_png_samples(line: bytearray, width: int, channels: int, depth: int) -> list[int]:
    n = width * channels
    if depth == 8:
        return list(line[:n])
    if depth == 16:
        return [line[2 * i] for i in range(n)]
    out: list[int] = []
    per_byte = 8 // depth
    mask = (1 << depth) - 1
    for byte in line:
        for k in range(per_byte):
            shift = 8 - depth * (k + 1)
            out.append((byte >> shift) & mask)
            if len(out) == n:
                return out
    return out


def _decode_png_pure_python(data: bytes, label: str = "<bytes>") -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    """Decode non-interlaced PNG bytes into (width, height, RGB rows) composited over white."""
    if data[:8] != _PNG_SIG:
        raise ValueError(f"Invalid PNG signature: {label}")
    pos = 8
    ihdr = None
    plte: list[tuple[int, int, int]] | None = None
    trns: bytes | None = None
    idat: list[bytes] = []
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", chunk)
        elif ctype == b"PLTE":
            plte = [
                (chunk[i], chunk[i + 1], chunk[i + 2])
                for i in range(0, len(chunk) - 2, 3)
            ]
        elif ctype == b"tRNS":
            trns = chunk
        elif ctype == b"IDAT":
            idat.append(chunk)
        elif ctype == b"IEND":
            break
    if ihdr is None:
        raise ValueError(f"PNG missing IHDR: {label}")
    width, height, depth, color, _comp, _filt, interlace = ihdr
    if interlace:
        raise ValueError(f"Interlaced PNG unsupported in pure-Python decoder: {label}")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if channels is None or depth not in (1, 2, 4, 8, 16):
        raise ValueError(f"Unsupported PNG color/depth: {color}/{depth}")
    if color == 3 and plte is None:
        raise ValueError("Indexed PNG missing PLTE chunk")

    bits = depth * channels
    bpp = max(1, bits // 8)
    stride = (width * bits + 7) // 8
    raw = zlib.decompress(b"".join(idat))
    lines = _unfilter_png(raw, height, stride, bpp)
    scale = 255 // ((1 << depth) - 1) if depth < 8 else 1
    alpha_pal = list(trns) if (color == 3 and trns) else []
    trns_gray = struct.unpack(">H", trns[:2])[0] if (color == 0 and trns and len(trns) >= 2) else None
    trns_rgb = struct.unpack(">HHH", trns[:6]) if (color == 2 and trns and len(trns) >= 6) else None

    rows: list[list[tuple[int, int, int]]] = []
    for line in lines:
        samples = _extract_png_samples(line, width, channels, depth)
        row: list[tuple[int, int, int]] = []
        if color == 0:
            for v in samples:
                g = v * scale
                if trns_gray is not None and v == trns_gray:
                    row.append((255, 255, 255))
                else:
                    row.append((g, g, g))
        elif color == 2:
            for i in range(0, len(samples), 3):
                rgb = (samples[i], samples[i + 1], samples[i + 2])
                if trns_rgb is not None and rgb == trns_rgb:
                    row.append((255, 255, 255))
                else:
                    row.append(rgb)
        elif color == 3:
            assert plte is not None
            for idx in samples:
                r, g, b = plte[idx] if idx < len(plte) else (0, 0, 0)
                a = alpha_pal[idx] if idx < len(alpha_pal) else 255
                row.append(_over_white(r, g, b, a))
        elif color == 4:
            for i in range(0, len(samples), 2):
                g = samples[i]
                row.append(_over_white(g, g, g, samples[i + 1]))
        else:
            for i in range(0, len(samples), 4):
                row.append(_over_white(samples[i], samples[i + 1], samples[i + 2], samples[i + 3]))
        rows.append(row)
    return width, height, rows


def load_rgb_image(path: Path | str, *, force_pure_python: bool = False):
    """Load an image composited onto solid white (255, 255, 255).

    Returns ``numpy.ndarray`` (H, W, 3) uint8 when PIL+numpy are installed and
    ``force_pure_python`` is False; otherwise returns pure-Python ``(width, height, rows)``.
    """
    file_path = Path(path).expanduser().resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"Image file not found: {file_path}")

    if not force_pure_python:
        pil_image = _try_import_pil_image()
        np = _try_import_numpy()
        if pil_image is not None and np is not None:
            with pil_image.open(file_path) as im:
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    rgba = im.convert("RGBA")
                    bg = pil_image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    rgb = pil_image.alpha_composite(bg, rgba).convert("RGB")
                else:
                    rgb = im.convert("RGB")
                return np.asarray(rgb, dtype=np.uint8)

    data = file_path.read_bytes()
    if data[:8] == _PNG_SIG:
        try:
            return _decode_png_pure_python(data, str(file_path))
        except ValueError:
            if sys.platform != "darwin":
                raise
    if sys.platform == "darwin":
        with tempfile.TemporaryDirectory(prefix="ui-scoring-sips-") as tmp:
            converted = Path(tmp) / "converted.png"
            proc = subprocess.run(
                ["/usr/bin/sips", "-s", "format", "png", str(file_path), "--out", str(converted)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and converted.is_file():
                return _decode_png_pure_python(converted.read_bytes(), str(file_path))
    raise ValueError(f"Unable to decode image without PIL: {file_path}")


def _pil_to_rgb_rep(img: Any):
    """Convert PIL.Image to numpy array (if numpy installed) or pure-Python tuple."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        pil_image = _try_import_pil_image()
        rgba = img.convert("RGBA")
        bg = pil_image.new("RGBA", rgba.size, (255, 255, 255, 255))
        rgb = pil_image.alpha_composite(bg, rgba).convert("RGB")
    else:
        rgb = img.convert("RGB")
    np = _try_import_numpy()
    if np is not None:
        return np.asarray(rgb, dtype=np.uint8)
    w, h = rgb.size
    flat = list(rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata())
    rows = [flat[y * w : (y + 1) * w] for y in range(h)]
    return w, h, rows


def _image_dimensions(img: Any) -> tuple[int, int]:
    if _is_numpy_array(img):
        return int(img.shape[1]), int(img.shape[0])
    if isinstance(img, tuple) and len(img) == 3:
        return int(img[0]), int(img[1])
    if hasattr(img, "size") and hasattr(img, "convert"):
        w, h = img.size
        return int(w), int(h)
    raise TypeError("Unsupported image representation; expected ndarray, (w, h, rows), or PIL.Image")


def _to_pure_python_rows(img: Any) -> tuple[int, int, list[list[tuple[int, int, int]]]]:
    if isinstance(img, tuple) and len(img) == 3:
        return int(img[0]), int(img[1]), img[2]
    if _is_numpy_array(img):
        h, w = int(img.shape[0]), int(img.shape[1])
        as_list = img.tolist()
        if img.ndim == 2:
            rows = [[(int(v), int(v), int(v)) for v in r] for r in as_list]
        else:
            rows = [[(int(p[0]), int(p[1]), int(p[2])) for p in r] for r in as_list]
        return w, h, rows
    if hasattr(img, "size") and hasattr(img, "convert"):
        converted = _pil_to_rgb_rep(img)
        return _to_pure_python_rows(converted)
    raise TypeError("Unsupported image representation")


def _to_numpy_rgb(img: Any, np: Any):
    if _is_numpy_array(img):
        arr = np.asarray(img)
        if arr.ndim == 2:
            arr = np.stack([arr, arr, arr], axis=-1)
        elif arr.ndim == 3 and arr.shape[2] == 4:
            rgb = arr[:, :, :3].astype(np.float64)
            alpha = arr[:, :, 3:4].astype(np.float64) / 255.0
            arr = np.clip(np.rint(rgb * alpha + 255.0 * (1.0 - alpha)), 0, 255).astype(np.uint8)
        elif arr.ndim == 3 and arr.shape[2] == 1:
            arr = np.repeat(arr, 3, axis=-1)
        return arr
    if isinstance(img, tuple) and len(img) == 3:
        w, h, rows = img
        if h == 0 or w == 0:
            return np.zeros((h, w, 3), dtype=np.uint8)
        return np.asarray(rows, dtype=np.uint8)
    if hasattr(img, "size") and hasattr(img, "convert"):
        return _pil_to_rgb_rep(img)
    raise TypeError("Unsupported image representation")


def is_blank_rgb(img: Any, tolerance: int = 4) -> bool:
    """Detect uniform solid-color (blank white/black) screenshots, matching visual_diff.is_blank_image."""
    if _is_numpy_array(img):
        np = _try_import_numpy()
        arr = _to_numpy_rgb(img, np)
        h, w = int(arr.shape[0]), int(arr.shape[1])
        if w == 0 or h == 0:
            return True
        step_y = max(1, h // 64)
        step_x = max(1, w // 64)
        sub = arr[::step_y, ::step_x].astype(np.int16)
        first = sub[0, 0]
        return bool(np.max(np.abs(sub - first)) <= tolerance)

    w, h, rows = _to_pure_python_rows(img)
    if w == 0 or h == 0:
        return True
    first = rows[0][0]
    step_y = max(1, h // 64)
    step_x = max(1, w // 64)
    for y in range(0, h, step_y):
        row = rows[y]
        for x in range(0, w, step_x):
            p = row[x]
            if max(abs(p[0] - first[0]), abs(p[1] - first[1]), abs(p[2] - first[2])) > tolerance:
                return False
    return True


def _resize_rows_bilinear(
    rows: list[list[tuple[int, int, int]]],
    width: int,
    height: int,
    target_w: int,
    target_h: int,
) -> list[list[tuple[int, int, int]]]:
    if width == target_w and height == target_h:
        return rows
    x_ratio = (width - 1) / float(max(1, target_w - 1)) if target_w > 1 else 0.0
    y_ratio = (height - 1) / float(max(1, target_h - 1)) if target_h > 1 else 0.0
    xs = []
    for x in range(target_w):
        gx = x * x_ratio
        x0 = min(width - 1, int(gx))
        x1 = min(width - 1, x0 + 1)
        xs.append((x0, x1, gx - x0))
    out: list[list[tuple[int, int, int]]] = []
    for y in range(target_h):
        gy = y * y_ratio
        y0 = min(height - 1, int(gy))
        y1 = min(height - 1, y0 + 1)
        fy = gy - y0
        fy0 = 1.0 - fy
        row0 = rows[y0]
        row1 = rows[y1]
        new_row: list[tuple[int, int, int]] = []
        for x0, x1, fx in xs:
            fx0 = 1.0 - fx
            p00, p10 = row0[x0], row0[x1]
            p01, p11 = row1[x0], row1[x1]
            r = int(round((p00[0] * fx0 + p10[0] * fx) * fy0 + (p01[0] * fx0 + p11[0] * fx) * fy))
            g = int(round((p00[1] * fx0 + p10[1] * fx) * fy0 + (p01[1] * fx0 + p11[1] * fx) * fy))
            b = int(round((p00[2] * fx0 + p10[2] * fx) * fy0 + (p01[2] * fx0 + p11[2] * fx) * fy))
            new_row.append((max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))
        out.append(new_row)
    return out


def resize_rgb(img: Any, target_w: int, target_h: int):
    """Resize RGB image to (target_w, target_h) with deterministic bilinear resampling across backends."""
    w, h = _image_dimensions(img)
    if w == target_w and h == target_h:
        return img
    if _is_numpy_array(img):
        np = _try_import_numpy()
        arr = _to_numpy_rgb(img, np)
        x_ratio = (w - 1) / float(max(1, target_w - 1)) if target_w > 1 else 0.0
        y_ratio = (h - 1) / float(max(1, target_h - 1)) if target_h > 1 else 0.0
        xs = np.arange(target_w, dtype=np.float64) * x_ratio
        ys = np.arange(target_h, dtype=np.float64) * y_ratio
        x0 = np.minimum(w - 1, np.floor(xs).astype(np.int64))
        y0 = np.minimum(h - 1, np.floor(ys).astype(np.int64))
        x1 = np.minimum(w - 1, x0 + 1)
        y1 = np.minimum(h - 1, y0 + 1)
        fx = (xs - x0)[None, :, None]
        fy = (ys - y0)[:, None, None]
        arr_f = arr.astype(np.float64)
        top = arr_f[y0][:, x0] * (1.0 - fx) + arr_f[y0][:, x1] * fx
        bot = arr_f[y1][:, x0] * (1.0 - fx) + arr_f[y1][:, x1] * fx
        out = top * (1.0 - fy) + bot * fy
        return np.clip(np.rint(out), 0, 255).astype(np.uint8)

    pw, ph, rows = _to_pure_python_rows(img)
    return target_w, target_h, _resize_rows_bilinear(rows, pw, ph, target_w, target_h)


# ------------------------------------------------------------------ PSNR / SSIM / LPIPS


def compute_psnr(img_a: Any, img_b: Any) -> tuple[float | None, float, bool]:
    """Compute PSNR (dB) and normalized score clip((psnr - 15) / 30, 0, 1).

    Returns ``(raw_psnr_db_or_none_if_exact, psnr_norm, exact_match)``.
    When MSE == 0, returns ``(None, 1.0, True)``.
    """
    use_np = _is_numpy_array(img_a) or _is_numpy_array(img_b)
    if not use_np and (hasattr(img_a, "convert") or hasattr(img_b, "convert")):
        use_np = _try_import_numpy() is not None

    if use_np:
        np = _try_import_numpy()
        if np is not None:
            a = _to_numpy_rgb(img_a, np).astype(np.float64)
            b = _to_numpy_rgb(img_b, np).astype(np.float64)
            if a.shape != b.shape:
                raise ValueError(f"PSNR image shapes do not match: {a.shape} vs {b.shape}")
            diff = a - b
            mse = float(np.mean(diff * diff))
            if mse == 0.0:
                return None, 1.0, True
            psnr_db = 10.0 * math.log10((255.0 * 255.0) / mse)
            psnr_norm = max(0.0, min(1.0, (psnr_db - 15.0) / 30.0))
            return psnr_db, psnr_norm, False

    wa, ha, rows_a = _to_pure_python_rows(img_a)
    wb, hb, rows_b = _to_pure_python_rows(img_b)
    if (wa, ha) != (wb, hb):
        raise ValueError(f"PSNR image dimensions do not match: {(wa, ha)} vs {(wb, hb)}")
    total_vals = wa * ha * 3
    if total_vals == 0:
        return None, 1.0, True
    sq_sum = 0.0
    for y in range(ha):
        ra = rows_a[y]
        rb = rows_b[y]
        for x in range(wa):
            pa = ra[x]
            pb = rb[x]
            dr = pa[0] - pb[0]
            dg = pa[1] - pb[1]
            db = pa[2] - pb[2]
            sq_sum += dr * dr + dg * dg + db * db
    mse = sq_sum / float(total_vals)
    if mse == 0.0:
        return None, 1.0, True
    psnr_db = 10.0 * math.log10((255.0 * 255.0) / mse)
    psnr_norm = max(0.0, min(1.0, (psnr_db - 15.0) / 30.0))
    return psnr_db, psnr_norm, False


def _gaussian_kernel_1d(size: int = _SSIM_WIN_SIZE, sigma: float = _SSIM_SIGMA) -> list[float]:
    if size <= 1:
        return [1.0]
    half = size // 2
    weights = [math.exp(-((i - half) ** 2) / (2.0 * sigma * sigma)) for i in range(size)]
    total = sum(weights)
    return [w / total for w in weights]


def _effective_ssim_window(width: int, height: int) -> int:
    min_dim = min(width, height)
    if min_dim >= _SSIM_WIN_SIZE:
        return _SSIM_WIN_SIZE
    return min_dim if min_dim % 2 == 1 else max(1, min_dim - 1)


def _convolve_2d_valid_np(arr: Any, kernel: Any, np: Any):
    k = len(kernel)
    if k == 1:
        return arr * kernel[0]
    h, w = arr.shape[:2]
    out_w = w - k + 1
    horiz = np.zeros((h, out_w) + arr.shape[2:], dtype=np.float64)
    for i, weight in enumerate(kernel):
        horiz += weight * arr[:, i : i + out_w]
    out_h = h - k + 1
    vert = np.zeros((out_h, out_w) + arr.shape[2:], dtype=np.float64)
    for i, weight in enumerate(kernel):
        vert += weight * horiz[i : i + out_h, :]
    return vert


def _convolve_2d_valid_py(plane: list[list[float]], kernel: list[float]) -> list[list[float]]:
    k = len(kernel)
    h = len(plane)
    w = len(plane[0]) if h else 0
    if k == 1:
        return plane
    out_w = w - k + 1
    out_h = h - k + 1
    if k == 11:
        k0, k1, k2, k3, k4, k5, k6, k7, k8, k9, k10 = kernel
        horiz = [
            [
                k0 * r[x]
                + k1 * r[x + 1]
                + k2 * r[x + 2]
                + k3 * r[x + 3]
                + k4 * r[x + 4]
                + k5 * r[x + 5]
                + k6 * r[x + 6]
                + k7 * r[x + 7]
                + k8 * r[x + 8]
                + k9 * r[x + 9]
                + k10 * r[x + 10]
                for x in range(out_w)
            ]
            for r in plane
        ]
        return [
            [
                k0 * r0[x]
                + k1 * r1[x]
                + k2 * r2[x]
                + k3 * r3[x]
                + k4 * r4[x]
                + k5 * r5[x]
                + k6 * r6[x]
                + k7 * r7[x]
                + k8 * r8[x]
                + k9 * r9[x]
                + k10 * r10[x]
                for x in range(out_w)
            ]
            for r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10 in zip(
                horiz,
                horiz[1:],
                horiz[2:],
                horiz[3:],
                horiz[4:],
                horiz[5:],
                horiz[6:],
                horiz[7:],
                horiz[8:],
                horiz[9:],
                horiz[10:],
            )
        ]
    horiz = []
    for y in range(h):
        row = plane[y]
        hrow = [0.0] * out_w
        for i, weight in enumerate(kernel):
            for x in range(out_w):
                hrow[x] += weight * row[x + i]
        horiz.append(hrow)
    vert: list[list[float]] = []
    for y in range(out_h):
        vrow = [0.0] * out_w
        for i, weight in enumerate(kernel):
            hrow = horiz[y + i]
            for x in range(out_w):
                vrow[x] += weight * hrow[x]
        vert.append(vrow)
    return vert


def _compute_ssim_pure_python(
    wa: int,
    ha: int,
    rows_a: list[list[tuple[int, int, int]]],
    rows_b: list[list[tuple[int, int, int]]],
) -> tuple[float, float]:
    # Compute at full resolution (matching the numpy path deterministically).
    win = _effective_ssim_window(wa, ha)
    kernel = _gaussian_kernel_1d(win, _SSIM_SIGMA)
    channel_means: list[float] = []
    for ch in range(3):
        pa = [[float(row[x][ch]) for x in range(wa)] for row in rows_a]
        pb = [[float(row[x][ch]) for x in range(wa)] for row in rows_b]
        mu_a = _convolve_2d_valid_py(pa, kernel)
        mu_b = _convolve_2d_valid_py(pb, kernel)
        pa2 = [[v * v for v in row] for row in pa]
        pb2 = [[v * v for v in row] for row in pb]
        pab = [[pa[y][x] * pb[y][x] for x in range(wa)] for y in range(ha)]
        va = _convolve_2d_valid_py(pa2, kernel)
        vb = _convolve_2d_valid_py(pb2, kernel)
        vab = _convolve_2d_valid_py(pab, kernel)

        out_h = len(mu_a)
        out_w = len(mu_a[0]) if out_h else 0
        total = 0.0
        count = out_h * out_w
        for y in range(out_h):
            ma_row, mb_row = mu_a[y], mu_b[y]
            va_row, vb_row, vab_row = va[y], vb[y], vab[y]
            for x in range(out_w):
                ma = ma_row[x]
                mb = mb_row[x]
                ma2 = ma * ma
                mb2 = mb * mb
                mab = ma * mb
                sa2 = max(0.0, va_row[x] - ma2)
                sb2 = max(0.0, vb_row[x] - mb2)
                sab = vab_row[x] - mab
                num = (2.0 * mab + _SSIM_C1) * (2.0 * sab + _SSIM_C2)
                den = (ma2 + mb2 + _SSIM_C1) * (sa2 + sb2 + _SSIM_C2)
                total += num / den
        channel_means.append(total / float(max(1, count)))
    raw_ssim = sum(channel_means) / 3.0
    return raw_ssim, max(0.0, min(1.0, raw_ssim))


def compute_ssim(img_a: Any, img_b: Any) -> tuple[float, float]:
    """Compute Wang et al. (2004) 11x11 Gaussian SSIM (sigma=1.5) averaged over RGB channels.

    Returns ``(raw_ssim, ssim_norm)`` where ``ssim_norm = clip(raw_ssim, 0.0, 1.0)``.
    """
    use_np = _is_numpy_array(img_a) or _is_numpy_array(img_b)
    if not use_np and (hasattr(img_a, "convert") or hasattr(img_b, "convert")):
        use_np = _try_import_numpy() is not None

    if use_np:
        np = _try_import_numpy()
        if np is not None:
            a = _to_numpy_rgb(img_a, np).astype(np.float64)
            b = _to_numpy_rgb(img_b, np).astype(np.float64)
            if a.shape != b.shape:
                raise ValueError(f"SSIM image shapes do not match: {a.shape} vs {b.shape}")
            h, w = int(a.shape[0]), int(a.shape[1])
            if h == 0 or w == 0:
                return 1.0, 1.0
            win = _effective_ssim_window(w, h)
            kernel = np.asarray(_gaussian_kernel_1d(win, _SSIM_SIGMA), dtype=np.float64)
            mu_a = _convolve_2d_valid_np(a, kernel, np)
            mu_b = _convolve_2d_valid_np(b, kernel, np)
            mu_a_sq = mu_a * mu_a
            mu_b_sq = mu_b * mu_b
            mu_ab = mu_a * mu_b
            sigma_a_sq = np.maximum(0.0, _convolve_2d_valid_np(a * a, kernel, np) - mu_a_sq)
            sigma_b_sq = np.maximum(0.0, _convolve_2d_valid_np(b * b, kernel, np) - mu_b_sq)
            sigma_ab = _convolve_2d_valid_np(a * b, kernel, np) - mu_ab
            num = (2.0 * mu_ab + _SSIM_C1) * (2.0 * sigma_ab + _SSIM_C2)
            den = (mu_a_sq + mu_b_sq + _SSIM_C1) * (sigma_a_sq + sigma_b_sq + _SSIM_C2)
            raw_ssim = float(np.mean(num / den))
            return raw_ssim, max(0.0, min(1.0, raw_ssim))

    wa, ha, rows_a = _to_pure_python_rows(img_a)
    wb, hb, rows_b = _to_pure_python_rows(img_b)
    if (wa, ha) != (wb, hb):
        raise ValueError(f"SSIM image dimensions do not match: {(wa, ha)} vs {(wb, hb)}")
    if wa == 0 or ha == 0:
        return 1.0, 1.0
    return _compute_ssim_pure_python(wa, ha, rows_a, rows_b)


def _spec_exists(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def lpips_availability() -> dict:
    """Fast non-downloading check for optional torch + lpips visual scoring dependencies."""
    missing = [name for name in ("torch", "lpips") if not _spec_exists(name)]
    available = len(missing) == 0
    return {
        "available": available,
        "backend": "lpips-alex" if available else None,
        "missing": missing,
        "install_hint": "uv sync --extra visual  # or: pip install '.[visual]'",
    }


def _compute_lpips_detail(
    img_a: Any,
    img_b: Any,
    *,
    lpips_fn: Callable[[Any, Any], float] | None = None,
) -> tuple[float | None, float | None, str, str | None]:
    global _LPIPS_MODEL, _LPIPS_LOAD_ERROR

    if lpips_fn is not None:
        try:
            raw = lpips_fn(img_a, img_b)
        except Exception as exc:
            return None, None, "lpips_missing", f"{type(exc).__name__}: {exc}"
        raw_val = _finite_float(raw)
        if raw_val is None:
            return None, None, "lpips_missing", "lpips_fn returned non-finite value"
        norm_val = math.exp(-raw_val / 0.5)
        return raw_val, norm_val, "computed", None

    avail = lpips_availability()
    if not avail["available"]:
        return None, None, "lpips_missing", None

    try:
        import lpips  # type: ignore[import-not-found]
        import torch  # type: ignore[import-not-found]

        if _LPIPS_MODEL is None:
            if _LPIPS_LOAD_ERROR is not None:
                return None, None, "lpips_missing", _LPIPS_LOAD_ERROR
            model = lpips.LPIPS(net="alex")
            model.eval()
            _LPIPS_MODEL = model

        np = _try_import_numpy()
        wa, ha = _image_dimensions(img_a)
        a_in, b_in = img_a, img_b
        if min(wa, ha) < 32:
            target_w = max(32, wa)
            target_h = max(32, ha)
            a_in = resize_rgb(a_in, target_w, target_h)
            b_in = resize_rgb(b_in, target_w, target_h)

        if np is not None:
            arr_a = _to_numpy_rgb(a_in, np).astype(np.float32) / 127.5 - 1.0
            arr_b = _to_numpy_rgb(b_in, np).astype(np.float32) / 127.5 - 1.0
            ta = torch.from_numpy(arr_a).permute(2, 0, 1).unsqueeze(0)
            tb = torch.from_numpy(arr_b).permute(2, 0, 1).unsqueeze(0)
        else:
            _, _, rows_a = _to_pure_python_rows(a_in)
            _, _, rows_b = _to_pure_python_rows(b_in)
            ta = torch.tensor(rows_a, dtype=torch.float32).permute(2, 0, 1).unsqueeze(0) / 127.5 - 1.0
            tb = torch.tensor(rows_b, dtype=torch.float32).permute(2, 0, 1).unsqueeze(0) / 127.5 - 1.0

        with torch.no_grad():
            raw_val = _finite_float(float(_LPIPS_MODEL(ta, tb).item()))
        if raw_val is None:
            return None, None, "lpips_missing", "lpips model returned non-finite value"
        norm_val = math.exp(-raw_val / 0.5)
        return raw_val, norm_val, "computed", None
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        if _LPIPS_MODEL is None:
            _LPIPS_LOAD_ERROR = err_msg
        return None, None, "lpips_missing", err_msg


def compute_lpips(
    img_a: Any,
    img_b: Any,
    *,
    lpips_fn: Callable[[Any, Any], float] | None = None,
) -> tuple[float | None, float | None, str]:
    """Compute LPIPS perceptual distance and normalized score exp(-x / 0.5).

    Returns ``(raw_lpips, lpips_norm, status)`` where status is ``"computed"`` or ``"lpips_missing"``.
    """
    raw, norm, status, _ = _compute_lpips_detail(img_a, img_b, lpips_fn=lpips_fn)
    return raw, norm, status


# ------------------------------------------------------------------ U2 Scoring


def _extract_image_path(item: Any) -> str | None:
    if isinstance(item, dict):
        val = item.get("path")
        return val if isinstance(val, str) and val.strip() else None
    if isinstance(item, (str, Path)) and str(item).strip():
        return str(item)
    return None


def _pair_window_images(
    gold_items: list[dict],
    cand_items: list[dict],
) -> list[tuple[dict, dict]]:
    """Deterministically pair Gold and Candidate window screenshots by area & aspect ratio."""
    b_sorted = sorted(
        gold_items,
        key=lambda item: (-item["area"], -item["aspect"], item["path"]),
    )
    c_sorted = sorted(
        cand_items,
        key=lambda item: (-item["area"], -item["aspect"], item["path"]),
    )
    remaining = list(enumerate(c_sorted))
    pairs: list[tuple[dict, dict]] = []
    for b_item in b_sorted:
        if not remaining:
            break
        best_pos = 0
        best_cost = float("inf")
        for pos, (orig_idx, c_item) in enumerate(remaining):
            aspect_cost = abs(math.log(max(1e-6, c_item["aspect"]) / max(1e-6, b_item["aspect"])))
            area_cost = abs(math.log(max(1.0, float(c_item["area"])) / max(1.0, float(b_item["area"]))))
            cost = aspect_cost + 0.5 * area_cost
            if cost < best_cost or (cost == best_cost and orig_idx < remaining[best_pos][0]):
                best_cost = cost
                best_pos = pos
        _, chosen = remaining.pop(best_pos)
        pairs.append((b_item, chosen))
    return pairs


def score_u2_checkpoint(
    gold_u2: dict,
    candidate_images: list[Any] | None,
    *,
    gold_dir: Path | str | None = None,
    artifacts_dir: Path | str | None = None,
    capture_status: str = "ok",
    u2_config: dict | None = None,
    lpips_fn: Callable[[Any, Any], float] | None = None,
    force_pure_python: bool = False,
    strict_candidate_dir: Path | str | None = None,
    case_id: str | None = None,
) -> dict:
    """Evaluate U2 visual similarity (SSIM + PSNR + pluggable LPIPS; no VLM) for a checkpoint."""
    if not isinstance(gold_u2, dict) or gold_u2.get("status") == "not_applicable":
        return {
            "status": "not_applicable",
            "reason": (gold_u2 or {}).get("reason", "visual_not_selected"),
            "score": None,
            "passed": None,
            "lpips_status": "not_applicable",
            "degraded": False,
            "degraded_reason": None,
            "weights_used": None,
            "window_count_gold": 0,
            "window_count_candidate": 0,
            "pairs": [],
        }

    ref_specs = list(gold_u2.get("reference_images") or [])
    cand_specs = list(candidate_images or [])

    if capture_status == "missing":
        return {
            "status": "invalid",
            "reason": "unreached_checkpoint",
            "unreached": True,
            "score": None,
            "passed": False,
            "lpips_status": "not_applicable",
            "degraded": False,
            "degraded_reason": None,
            "weights_used": None,
            "window_count_gold": len(ref_specs),
            "window_count_candidate": len(cand_specs),
            "pairs": [],
        }

    if capture_status != "ok" or not cand_specs:
        return {
            "status": "invalid",
            "reason": "missing_or_unstable_visual",
            "score": 0.0,
            "passed": False,
            "lpips_status": "not_applicable",
            "degraded": False,
            "degraded_reason": None,
            "weights_used": None,
            "window_count_gold": len(ref_specs),
            "window_count_candidate": len(cand_specs),
            "pairs": [],
        }
    if not ref_specs:
        return {
            "status": "invalid",
            "reason": "missing_reference_images",
            "score": 0.0,
            "passed": False,
            "lpips_status": "not_applicable",
            "degraded": False,
            "degraded_reason": None,
            "weights_used": None,
            "window_count_gold": 0,
            "window_count_candidate": len(cand_specs),
            "pairs": [],
        }

    def load_entries(
        specs: list[Any],
        base: Path | str | None,
        *,
        strict_dir: Path | str | None = None,
        strict_case_id: str | None = None,
    ) -> list[dict]:
        loaded: list[dict] = []
        for idx, spec in enumerate(specs):
            raw_path = _extract_image_path(spec)
            if raw_path is None:
                raise ValueError(f"Missing image path at index {idx}")
            resolved = _resolve_path(
                raw_path,
                base,
                strict_candidate_dir=strict_dir,
                case_id=strict_case_id,
            )
            img = load_rgb_image(resolved, force_pure_python=force_pure_python)
            w, h = _image_dimensions(img)
            loaded.append({
                "path": raw_path,
                "resolved": str(resolved),
                "img": img,
                "width": w,
                "height": h,
                "area": w * h,
                "aspect": w / float(max(1, h)),
            })
        return loaded

    try:
        gold_loaded = load_entries(ref_specs, gold_dir)
        cand_loaded = load_entries(
            cand_specs,
            artifacts_dir,
            strict_dir=strict_candidate_dir,
            strict_case_id=case_id,
        )
    except (HarnessError, OSError, ValueError, TypeError) as exc:
        return {
            "status": "invalid",
            "reason": "unreadable_image",
            "error": str(exc),
            "score": 0.0,
            "passed": False,
            "lpips_status": "not_applicable",
            "degraded": False,
            "degraded_reason": None,
            "weights_used": None,
            "window_count_gold": len(ref_specs),
            "window_count_candidate": len(cand_specs),
            "pairs": [],
        }

    cfg = normalize_u2_config(u2_config)
    w_ssim = float(cfg["weights"]["ssim"])
    w_lpips = float(cfg["weights"]["lpips"])
    w_psnr = float(cfg["weights"]["psnr"])
    fallback_w_ssim = float(U2_FALLBACK_WEIGHTS["ssim"])
    fallback_w_psnr = float(U2_FALLBACK_WEIGHTS["psnr"])
    fallback_weights = {
        "ssim": fallback_w_ssim,
        "psnr": fallback_w_psnr,
    }

    paired = _pair_window_images(gold_loaded, cand_loaded)
    count_penalty = len(paired) / float(max(len(gold_loaded), len(cand_loaded)))

    pair_records: list[dict] = []
    lpips_errors: list[str] = []

    for b_item, c_item in paired:
        b_img = b_item["img"]
        c_img = c_item["img"]
        wb, hb = b_item["width"], b_item["height"]
        wc, hc = c_item["width"], c_item["height"]

        blank_b = is_blank_rgb(b_img)
        blank_c = is_blank_rgb(c_img)
        blank_candidate = bool(blank_c and not blank_b)

        resized = (wc, hc) != (wb, hb)
        size_ratio = round((wc * hc) / float(max(1, wb * hb)), 4)
        c_cmp = resize_rgb(c_img, wb, hb) if resized else c_img

        raw_ssim, ssim_norm = compute_ssim(b_img, c_cmp)
        raw_psnr, psnr_norm, exact_match = compute_psnr(b_img, c_cmp)
        raw_lpips, lpips_norm, pair_lpips_status, lpips_err = _compute_lpips_detail(
            b_img, c_cmp, lpips_fn=lpips_fn
        )
        if lpips_err:
            lpips_errors.append(lpips_err)

        if pair_lpips_status == "computed" and lpips_norm is not None:
            pair_weights = {"ssim": w_ssim, "lpips": w_lpips, "psnr": w_psnr}
            pair_score = w_ssim * ssim_norm + w_lpips * lpips_norm + w_psnr * psnr_norm
            pair_degraded = False
            pair_degraded_reason = None
        else:
            pair_weights = dict(fallback_weights)
            pair_score = fallback_w_ssim * ssim_norm + fallback_w_psnr * psnr_norm
            pair_degraded = True
            pair_degraded_reason = "lpips_missing"

        if blank_candidate:
            pair_score = 0.0

        pair_records.append({
            "gold_image": b_item["path"],
            "candidate_image": c_item["path"],
            "gold_size": [wb, hb],
            "candidate_size": [wc, hc],
            "resized": resized,
            "size_ratio": size_ratio,
            "blank_gold": blank_b,
            "blank_candidate": blank_candidate,
            "exact_match": exact_match,
            "ssim": _round_finite(raw_ssim, 6),
            "ssim_norm": _round_finite(ssim_norm, 6),
            "psnr_db": _round_finite(raw_psnr, 4),
            "psnr_norm": _round_finite(psnr_norm, 6),
            "lpips": _round_finite(raw_lpips, 6),
            "lpips_norm": _round_finite(lpips_norm, 6),
            "lpips_status": pair_lpips_status,
            "degraded": pair_degraded,
            "degraded_reason": pair_degraded_reason,
            "weights_used": pair_weights,
            "score": _round_finite(pair_score, 4),
        })

    mean_pair_score = sum(float(p["score"] or 0.0) for p in pair_records) / float(len(pair_records))
    final_score = round(mean_pair_score * count_penalty, 4)
    any_blank = any(p["blank_candidate"] for p in pair_records)
    any_lpips_missing = any(p["lpips_status"] != "computed" for p in pair_records)
    lpips_status = "lpips_missing" if any_lpips_missing else "computed"
    degraded = any_lpips_missing
    degraded_reason = "lpips_missing" if degraded else None
    weights_used = dict(fallback_weights) if degraded else {"ssim": w_ssim, "lpips": w_lpips, "psnr": w_psnr}
    passed = bool(final_score >= U2_PASS_THRESHOLD and not any_blank)

    result = {
        "status": "passed" if passed else "failed",
        "score": final_score,
        "passed": passed,
        "pass_threshold": U2_PASS_THRESHOLD,
        "lpips_status": lpips_status,
        "degraded": degraded,
        "degraded_reason": degraded_reason,
        "weights_used": weights_used,
        "blank_candidate": any_blank,
        "window_count_gold": len(gold_loaded),
        "window_count_candidate": len(cand_loaded),
        "window_count_penalty": round(count_penalty, 4),
        "submetrics": {
            "ssim": _mean_finite((p["ssim"] for p in pair_records), 6),
            "psnr_db": _mean_finite((p["psnr_db"] for p in pair_records), 4),
            "lpips": _mean_finite((p["lpips"] for p in pair_records), 6),
            "ssim_norm": _mean_finite((p["ssim_norm"] for p in pair_records), 6),
            "psnr_norm": _mean_finite((p["psnr_norm"] for p in pair_records), 6),
            "lpips_norm": _mean_finite((p["lpips_norm"] for p in pair_records), 6),
        },
        "pairs": pair_records,
    }
    if lpips_errors:
        result["lpips_error"] = lpips_errors[0]
    return result


# ------------------------------------------------------------------ Run-level Aggregator


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_gold_parts(gold: Any) -> tuple[Path | None, dict, dict, list[dict]]:
    gold_root_raw = _get_field(gold, "root", None)
    if gold_root_raw is None:
        gold_root_raw = _get_field(gold, "path", None)
    gold_dir = Path(gold_root_raw).expanduser().resolve() if gold_root_raw is not None else None

    manifest = _get_field(gold, "manifest", None)
    if not isinstance(manifest, dict):
        manifest = {}

    ui_checks = _get_field(gold, "ui_checks", None)
    if ui_checks is None:
        values = _get_field(gold, "values", None)
        if isinstance(values, dict):
            ui_checks = values.get("ui_checks.json")
    if ui_checks is None:
        ui_map = _get_field(gold, "ui", None)
        if isinstance(ui_map, dict):
            ui_checks = {"checkpoints": list(ui_map.values())}

    if isinstance(ui_checks, list):
        ui_doc = {"checkpoints": ui_checks}
    elif isinstance(ui_checks, dict):
        ui_doc = ui_checks
    else:
        ui_doc = {"checkpoints": []}

    checkpoints = [item for item in (ui_doc.get("checkpoints") or []) if isinstance(item, dict)]
    return gold_dir, manifest, ui_doc, checkpoints


def _extract_candidate_episodes(run_results: dict) -> dict[str, dict]:
    """Normalize run_results from either `episodes` (dict/list) or `attempts` (harness_run.json)."""
    episodes_map: dict[str, dict] = {}
    raw_episodes = run_results.get("episodes")
    if isinstance(raw_episodes, dict):
        for ep_id, ep_data in raw_episodes.items():
            if isinstance(ep_data, dict):
                episodes_map[str(ep_id)] = ep_data
    elif isinstance(raw_episodes, list):
        for ep_data in raw_episodes:
            if isinstance(ep_data, dict):
                ep_id = ep_data.get("episode_id") or ep_data.get("id")
                if ep_id:
                    episodes_map[str(ep_id)] = ep_data

    raw_attempts = run_results.get("attempts")
    if isinstance(raw_attempts, list):
        for attempt in raw_attempts:
            if isinstance(attempt, dict) and attempt.get("episode_id"):
                episodes_map[str(attempt["episode_id"])] = attempt

    return episodes_map


def _collect_brand_tokens(manifest: dict, run_results: dict) -> list[str]:
    tokens: list[str] = []
    raw_explicit = manifest.get("brand_tokens")
    if isinstance(raw_explicit, (list, tuple)):
        tokens.extend(item.strip() for item in raw_explicit if isinstance(item, str) and item.strip())
    project_binding = manifest.get("project_binding")
    project_build = project_binding.get("build") if isinstance(project_binding, dict) else None
    for source in (
        manifest.get("original_a"),
        manifest.get("reference_b"),
        project_build,
        run_results.get("candidate"),
    ):
        if not isinstance(source, dict):
            continue
        for field in ("bundle_id", "display_name", "bundle_name", "name", "app_name"):
            val = source.get(field)
            if isinstance(val, str) and val.strip():
                tokens.append(val.strip())
        for path_key in ("path", "app_path"):
            raw_path = source.get(path_key)
            stem = _extract_app_name_from_path(raw_path)
            if stem:
                tokens.append(stem)
            if isinstance(raw_path, str) and raw_path.strip():
                tokens.extend(_extract_plist_app_names(raw_path))
    sorted_tokens, _, _ = _split_brand_tokens(tokens)
    return list(sorted_tokens)


def _is_unreached_entry(entry: dict) -> bool:
    return bool(entry.get("unreached")) or entry.get("reason") == "unreached_checkpoint"


def _aggregate_metric_entries(entries: list[dict]) -> dict:
    not_applicable = [item for item in entries if item.get("status") == "not_applicable"]
    applicable = [item for item in entries if item.get("status") != "not_applicable"]
    unreached = [item for item in applicable if _is_unreached_entry(item)]
    measured = [item for item in applicable if not _is_unreached_entry(item)]
    passed = [item for item in measured if item.get("status") == "passed"]
    failed = [item for item in measured if item.get("status") == "failed"]
    invalid = [item for item in applicable if item.get("status") == "invalid"]

    applicable_count = len(applicable)
    unreached_count = len(unreached)
    measured_count = len(measured)

    if applicable_count == 0:
        measured_mean_score = None
        measured_pass_rate = None
        mean_score = None
        pass_rate = None
        status = "not_applicable"
    else:
        if measured_count == 0:
            measured_mean_score = None
            measured_pass_rate = None
        else:
            measured_mean_score = round(
                sum(float(_finite_float(item.get("score")) or 0.0) for item in measured) / measured_count,
                4,
            )
            measured_pass_rate = round(len(passed) / float(measured_count), 4)
        mean_score = measured_mean_score
        pass_rate = round(len(passed) / float(applicable_count), 4)
        status = "invalid" if invalid else ("failed" if failed else "passed")

    return {
        "applicable_count": applicable_count,
        "not_applicable_count": len(not_applicable),
        "measured_count": measured_count,
        "unreached_count": unreached_count,
        "invalid_count": len(invalid),
        "passed_count": len(passed),
        "failed_count": len(failed),
        "mean_score": mean_score,
        "measured_mean_score": measured_mean_score,
        "pass_rate": pass_rate,
        "measured_pass_rate": measured_pass_rate,
        "status": status,
    }


def _finalize_ui_metrics_summary(
    checkpoint_results: list[dict],
    u2_config: dict,
    *,
    schema_version: int,
) -> dict:
    s1_entries = [item["S1"] for item in checkpoint_results]
    u1_entries = [item["U1"] for item in checkpoint_results]
    u2_entries = [item["U2"] for item in checkpoint_results]

    s1_summary = _aggregate_metric_entries(s1_entries)

    u1_summary = _aggregate_metric_entries(u1_entries)
    u1_measured = [
        item for item in u1_entries if item.get("status") != "not_applicable" and not _is_unreached_entry(item)
    ]
    u1_summary["transient"] = "not_measured"
    u1_summary["components_mean"] = {
        comp: _mean_finite(
            (item.get("components", {}).get(comp, {}).get("score") for item in u1_measured),
            4,
        )
        for comp in ("timeliness", "transition", "stability")
    }

    u2_summary = _aggregate_metric_entries(u2_entries)
    u2_measured = [
        item for item in u2_entries if item.get("status") != "not_applicable" and not _is_unreached_entry(item)
    ]
    u2_scored = [item for item in u2_measured if item.get("lpips_status") in {"computed", "lpips_missing"}]
    if not u2_scored:
        u2_lpips_status = "not_applicable"
        u2_degraded = False
        u2_degraded_reason = None
    elif any(item.get("lpips_status") == "lpips_missing" for item in u2_scored):
        u2_lpips_status = "lpips_missing"
        u2_degraded = True
        u2_degraded_reason = "lpips_missing"
    else:
        u2_lpips_status = "computed"
        u2_degraded = False
        u2_degraded_reason = None

    u2_summary["lpips_status"] = u2_lpips_status
    u2_summary["degraded"] = u2_degraded
    u2_summary["degraded_reason"] = u2_degraded_reason
    u2_summary["submetrics_mean"] = {
        "ssim": _mean_finite((item.get("submetrics", {}).get("ssim") for item in u2_measured), 6),
        "psnr_db": _mean_finite((item.get("submetrics", {}).get("psnr_db") for item in u2_measured), 4),
        "lpips": _mean_finite((item.get("submetrics", {}).get("lpips") for item in u2_measured), 6),
        "ssim_norm": _mean_finite((item.get("submetrics", {}).get("ssim_norm") for item in u2_measured), 6),
        "psnr_norm": _mean_finite((item.get("submetrics", {}).get("psnr_norm") for item in u2_measured), 6),
        "lpips_norm": _mean_finite((item.get("submetrics", {}).get("lpips_norm") for item in u2_measured), 6),
    }

    summary = {
        "schema_version": schema_version,
        "formula": {
            "u2_formula_version": u2_config["formula_version"],
            "u2_weights": dict(u2_config["weights"]),
            "u2_fallback_weights": dict(U2_FALLBACK_WEIGHTS),
            "u2_normalization": dict(u2_config["normalization"]),
            "u2_pass_threshold": U2_PASS_THRESHOLD,
            "lpips_status": u2_lpips_status,
            "degraded_reason": u2_degraded_reason,
        },
        "metrics": {
            "S1": s1_summary,
            "U1": u1_summary,
            "U2": u2_summary,
        },
        "checkpoints": checkpoint_results,
    }
    # Defensive JSON safety guarantee: verify zero NaN/Infinity values can ever escape.
    json.dumps(summary, allow_nan=False)
    return summary


def summarize_ui_metrics(
    gold: Any,
    run_results: dict,
    *,
    artifacts_dir: Path | str | None = None,
    lpips_fn: Callable[[Any, Any], float] | None = None,
) -> dict:
    """Compute run-level S1, U1, U2 UI metrics summary (strictly JSON-safe, no NaN/Infinity)."""
    run_results = run_results if isinstance(run_results, dict) else {}
    gold_dir, manifest, ui_doc, gold_checkpoints = _extract_gold_parts(gold)
    u2_config = normalize_u2_config(ui_doc.get("u2"))
    role_equivalence = manifest.get("role_equivalence") or ROLE_GROUPS
    normalization = manifest.get("normalization") or {}
    brand_tokens = _collect_brand_tokens(manifest, run_results)

    candidate_episodes = _extract_candidate_episodes(run_results)
    selected_raw = run_results.get("selected_episodes")
    if isinstance(selected_raw, list):
        selected_set: set[str] | None = {str(ep_id) for ep_id in selected_raw}
    elif candidate_episodes:
        selected_set = set(candidate_episodes.keys())
    else:
        selected_set = None

    filtered_gold_cps = [
        cp for cp in gold_checkpoints
        if selected_set is None or str(cp.get("episode_id")) in selected_set
    ]

    # Build per-episode checkpoint and action lookups for candidate run.
    ep_cp_lookup: dict[str, dict[str, dict]] = {}
    ep_action_before_ax: dict[str, dict[str, Any]] = {}
    for ep_id, ep_data in candidate_episodes.items():
        cp_map: dict[str, dict] = {}
        for cp in ep_data.get("checkpoints") or ():
            if isinstance(cp, dict):
                cp_id = cp.get("checkpoint_id") or cp.get("id")
                if cp_id:
                    cp_map[str(cp_id)] = cp
        ep_cp_lookup[ep_id] = cp_map

        act_map: dict[str, Any] = {}
        for act in ep_data.get("actions") or ():
            if isinstance(act, dict):
                act_id = act.get("action_id") or act.get("id")
                if act_id and act.get("before_ax") is not None:
                    act_map[str(act_id)] = act["before_ax"]
        ep_action_before_ax[ep_id] = act_map

    prev_ax_by_ep: dict[str, dict | None] = {}
    prev_sources_by_ep: dict[str, dict | None] = {}
    prev_gold_cp_by_ep: dict[str, dict | None] = {}
    checkpoint_results: list[dict] = []

    for g_cp in filtered_gold_cps:
        ep_id = str(g_cp.get("episode_id", ""))
        cp_id = str(g_cp.get("checkpoint_id", ""))
        c_cp = ep_cp_lookup.get(ep_id, {}).get(cp_id)
        capture_status = str(c_cp.get("capture_status", "ok")) if isinstance(c_cp, dict) else "missing"

        # Resolve Candidate C AX snapshot for S1 & U1.
        candidate_final_ax = None
        if isinstance(c_cp, dict):
            ax_ref = c_cp.get("ax") if isinstance(c_cp.get("ax"), dict) else c_cp.get("final_ax")
            candidate_final_ax = _load_ax_document(ax_ref, artifacts_dir)
            if candidate_final_ax is None:
                c_samples = c_cp.get("samples") or []
                if c_samples and isinstance(c_samples[-1], dict):
                    candidate_final_ax = _load_ax_document(c_samples[-1].get("ax"), artifacts_dir)

        after_action = (
            (g_cp.get("u1") or {}).get("action_id")
            if isinstance(g_cp.get("u1"), dict)
            else None
        )
        if after_action is None and isinstance(c_cp, dict):
            after_action = c_cp.get("after_action")

        candidate_before_ax = None
        if isinstance(c_cp, dict) and c_cp.get("before_ax") is not None:
            candidate_before_ax = _load_ax_document(c_cp.get("before_ax"), artifacts_dir)
        if candidate_before_ax is None and after_action:
            raw_act_before = ep_action_before_ax.get(ep_id, {}).get(str(after_action))
            if raw_act_before is not None:
                candidate_before_ax = _load_ax_document(raw_act_before, artifacts_dir)

        s1_res = score_s1_checkpoint(
            g_cp.get("s1") if isinstance(g_cp.get("s1"), dict) else {"status": "not_applicable", "reason": "missing_s1"},
            candidate_final_ax,
            capture_status=capture_status,
            role_equivalence=role_equivalence,
            normalization=normalization,
            brand_tokens=brand_tokens or None,
        )
        u1_res = score_u1_checkpoint(
            g_cp.get("u1") if isinstance(g_cp.get("u1"), dict) else {"status": "not_applicable", "reason": "missing_u1"},
            c_cp,
            artifacts_dir=artifacts_dir,
            gold_cp=g_cp,
            prev_gold_cp=prev_gold_cp_by_ep.get(ep_id),
            gold_dir=gold_dir,
            prev_candidate_ax=prev_ax_by_ep.get(ep_id),
            prev_candidate_sources=prev_sources_by_ep.get(ep_id),
            candidate_before_ax=candidate_before_ax,
            candidate_final_ax=candidate_final_ax,
            normalization=normalization,
        )
        u2_res = score_u2_checkpoint(
            g_cp.get("u2") if isinstance(g_cp.get("u2"), dict) else {"status": "not_applicable", "reason": "missing_u2"},
            c_cp.get("images") if isinstance(c_cp, dict) else None,
            gold_dir=gold_dir,
            artifacts_dir=artifacts_dir,
            capture_status=capture_status,
            u2_config=u2_config,
            lpips_fn=lpips_fn,
        )

        checkpoint_results.append({
            "id": g_cp.get("id") or f"{ep_id}.{cp_id}",
            "episode_id": ep_id,
            "checkpoint_id": cp_id,
            "selected_channels": g_cp.get("selected_channels"),
            "capture_status": capture_status,
            "S1": s1_res,
            "U1": u1_res,
            "U2": u2_res,
        })

        # Track previous checkpoint state for the next post-action U1 checkpoint in this episode.
        prev_gold_cp_by_ep[ep_id] = g_cp
        if candidate_final_ax is not None:
            prev_ax_by_ep[ep_id] = candidate_final_ax
        elif isinstance(c_cp, dict) and isinstance(c_cp.get("final_ax"), dict):
            prev_ax_by_ep[ep_id] = c_cp["final_ax"]

        if isinstance(c_cp, dict):
            c_samples = c_cp.get("samples") or []
            if c_samples and isinstance(c_samples[-1], dict) and isinstance(c_samples[-1].get("sources"), dict):
                if c_samples[-1]["sources"]:
                    prev_sources_by_ep[ep_id] = c_samples[-1]["sources"]
            elif isinstance(c_cp.get("sources"), dict) and c_cp["sources"]:
                prev_sources_by_ep[ep_id] = c_cp["sources"]

    return _finalize_ui_metrics_summary(checkpoint_results, u2_config, schema_version=1)


def _extract_v2_gold_checks(gold: Any) -> tuple[Path | None, dict, dict, list[dict]]:
    gold_root_raw = _get_field(gold, "root", None)
    if gold_root_raw is None:
        gold_root_raw = _get_field(gold, "path", None)
    gold_dir = Path(gold_root_raw).expanduser().resolve() if gold_root_raw is not None else None

    manifest = _get_field(gold, "manifest", None)
    if not isinstance(manifest, dict):
        manifest = {}

    ui_checks = _get_field(gold, "ui_checks", None)
    if ui_checks is None:
        values = _get_field(gold, "values", None)
        if isinstance(values, dict):
            ui_checks = values.get("ui_checks.json")
    if ui_checks is None:
        ui_map = _get_field(gold, "ui", None)
        if isinstance(ui_map, dict):
            ui_checks = {"checks": list(ui_map.values())}

    if isinstance(ui_checks, list):
        ui_doc = {"checks": ui_checks}
    elif isinstance(ui_checks, dict):
        ui_doc = ui_checks
    else:
        ui_doc = {"checks": []}

    raw_checks = ui_doc.get("checks")
    if not isinstance(raw_checks, list):
        raw_checks = ui_doc.get("checkpoints") or []
    checks = [item for item in raw_checks if isinstance(item, dict)]
    return gold_dir, manifest, ui_doc, checks


def _extract_v2_ui_captures(run_results: dict) -> dict[str, dict]:
    captures: dict[str, dict] = {}
    for case_res in run_results.get("results") or ():
        if not isinstance(case_res, dict):
            continue
        case_caps = case_res.get("ui_captures")
        if isinstance(case_caps, dict):
            for cid, cap in case_caps.items():
                if isinstance(cap, dict):
                    captures[str(cid)] = cap
        elif isinstance(case_caps, list):
            for cap in case_caps:
                if isinstance(cap, dict):
                    cid = cap.get("check_id") or cap.get("id")
                    if cid:
                        captures[str(cid)] = cap

    top_caps = run_results.get("ui_captures")
    if isinstance(top_caps, dict):
        for cid, cap in top_caps.items():
            if isinstance(cap, dict):
                captures[str(cid)] = cap
    elif isinstance(top_caps, list):
        for cap in top_caps:
            if isinstance(cap, dict):
                cid = cap.get("check_id") or cap.get("id")
                if cid:
                    captures[str(cid)] = cap
    return captures


def summarize_v2_ui_metrics(
    gold: Any,
    run_results: dict,
    *,
    artifacts_dir: Path | str | None = None,
    lpips_fn: Callable[[Any, Any], float] | None = None,
) -> dict:
    """Compute v2 run-level S1, U1, U2 UI metrics summary from `ui_checks.json` and `ui_captures`."""
    run_results = run_results if isinstance(run_results, dict) else {}
    gold_dir, manifest, ui_doc, gold_checks = _extract_v2_gold_checks(gold)
    u2_config = normalize_u2_config(ui_doc.get("u2"))
    role_equivalence = manifest.get("role_equivalence") or ROLE_GROUPS
    normalization = manifest.get("normalization") or {}
    brand_tokens = _collect_brand_tokens(manifest, run_results)

    case_results_list = [r for r in (run_results.get("results") or ()) if isinstance(r, dict)]
    case_result_by_id = {
        str(r["case_id"]): r for r in case_results_list if isinstance(r.get("case_id"), str) and r["case_id"]
    }

    raw_sel_cases = run_results.get("selected_cases")
    if isinstance(raw_sel_cases, (list, tuple, set, frozenset)):
        selected_cases_set: set[str] | None = {str(cid) for cid in raw_sel_cases}
    elif case_result_by_id:
        selected_cases_set = set(case_result_by_id)
    else:
        selected_cases_set = None

    raw_sel_metrics = run_results.get("selected_metrics")
    if isinstance(raw_sel_metrics, (list, tuple, set, frozenset)):
        selected_metrics_set: set[str] | None = {str(m) for m in raw_sel_metrics}
    elif case_results_list:
        selected_metrics_set = {str(r["metric"]) for r in case_results_list if r.get("metric")}
    else:
        selected_metrics_set = None

    gold_catalogs = _get_field(gold, "catalogs", None)
    if not isinstance(gold_catalogs, dict) or not gold_catalogs:
        all_gold_metrics = {str(c["metric"]) for c in gold_checks if c.get("metric") is not None}
        metric_to_cases: dict[str, set[str]] = {}
        for c in gold_checks:
            if c.get("metric") is not None and c.get("case_id") is not None:
                metric_to_cases.setdefault(str(c["metric"]), set()).add(str(c["case_id"]))
        all_gold_cases = {str(c["case_id"]) for c in gold_checks if c.get("case_id") is not None}
    else:
        all_gold_metrics = {str(m) for m in gold_catalogs}
        metric_to_cases = {
            str(m): {
                str(case["id"])
                for case in (cat.get("cases") or ())
                if isinstance(case, dict) and case.get("id")
            }
            for m, cat in gold_catalogs.items()
            if isinstance(cat, dict)
        }
        all_gold_cases = {cid for cids in metric_to_cases.values() for cid in cids}

    covers_all = (
        (selected_metrics_set is None and selected_cases_set is None)
        or (
            (selected_metrics_set is None or (bool(all_gold_metrics) and all_gold_metrics <= selected_metrics_set))
            and (selected_cases_set is None or (bool(all_gold_cases) and all_gold_cases <= selected_cases_set))
        )
    )

    def _covers_metric(metric_name: str) -> bool:
        if selected_metrics_set is not None and metric_name not in selected_metrics_set:
            return False
        if selected_cases_set is not None:
            expected_cases = metric_to_cases.get(metric_name)
            if expected_cases and not (expected_cases <= selected_cases_set):
                return False
        return True

    captures = _extract_v2_ui_captures(run_results)
    case_id_counts = Counter(
        str(c["case_id"]) for c in gold_checks if c.get("case_id") is not None
    )

    case_to_metric: dict[str, str] = {}
    for m_name, cids in metric_to_cases.items():
        for cid_item in cids:
            case_to_metric.setdefault(cid_item, m_name)

    filtered_checks: list[dict] = []
    for check in gold_checks:
        check_id = str(check.get("id", ""))
        cid = check.get("case_id")
        metric = check.get("metric")
        effective_metric = (
            str(metric)
            if metric is not None
            else (case_to_metric.get(str(cid)) if cid is not None else None)
        )
        if cid is not None:
            if (
                selected_metrics_set is not None
                and effective_metric is not None
                and effective_metric not in selected_metrics_set
            ):
                continue
            if selected_cases_set is not None and str(cid) not in selected_cases_set:
                continue
        elif metric is not None:
            m_str = str(metric)
            if not _covers_metric(m_str):
                if not (
                    check_id in captures
                    and (selected_metrics_set is None or m_str in selected_metrics_set)
                ):
                    continue
        else:
            if not (covers_all or check_id in captures):
                continue
        filtered_checks.append(check)

    checkpoint_results: list[dict] = []

    for g_check in filtered_checks:
        check_id = str(g_check.get("id", ""))
        case_id = g_check.get("case_id")
        metric = g_check.get("metric")
        label = str(g_check.get("label") or "")

        cap = captures.get(check_id)
        if cap is None and case_id is not None and case_id_counts[str(case_id)] == 1:
            cap = captures.get(str(case_id))

        owner_metric = metric
        if owner_metric is None and isinstance(cap, dict):
            owner_metric = cap.get("metric")
        if owner_metric is None and case_id is not None and str(case_id) in case_result_by_id:
            owner_metric = case_result_by_id[str(case_id)].get("metric")
        if owner_metric is None and case_id is not None:
            owner_metric = case_to_metric.get(str(case_id))
        is_ui_suite_check = str(owner_metric) == UI_SUITE_METRIC if owner_metric is not None else False

        capture_status = str(cap.get("capture_status", "ok")) if isinstance(cap, dict) else "missing"
        strict_dir = artifacts_dir if artifacts_dir is not None else None
        strict_case_id = str(case_id) if case_id is not None else None

        candidate_final_ax = None
        candidate_before_ax = None
        cand_u1_cp = None
        cand_images = None

        if isinstance(cap, dict):
            if strict_dir is not None and not _validate_candidate_capture_paths(
                cap, strict_dir, case_id=strict_case_id
            ):
                capture_status = "invalid_path"
            ax_ref = cap.get("ax") if cap.get("ax") is not None else cap.get("final_ax")
            candidate_final_ax = _load_ax_document(
                ax_ref,
                artifacts_dir,
                strict_candidate_dir=strict_dir,
                case_id=strict_case_id,
            )
            if cap.get("before_ax") is not None:
                candidate_before_ax = _load_ax_document(
                    cap.get("before_ax"),
                    artifacts_dir,
                    strict_candidate_dir=strict_dir,
                    case_id=strict_case_id,
                )

            cand_u1_cp = dict(cap)
            cand_u1_cp["capture_status"] = capture_status
            if "duration_ms" not in cand_u1_cp and cap.get("response_ms") is not None:
                cand_u1_cp["duration_ms"] = cap["response_ms"]
            if "final_ax" not in cand_u1_cp and ax_ref is not None:
                cand_u1_cp["final_ax"] = ax_ref
            if (
                not is_ui_suite_check
                and "business_predicates" not in cand_u1_cp
                and case_id is not None
                and str(case_id) in case_result_by_id
            ):
                c_res = case_result_by_id[str(case_id)]
                cand_u1_cp["business_predicates"] = "passed" if c_res.get("status") == "passed" else "failed"

            cand_images = cap.get("images") if cap.get("images") is not None else cap.get("screenshots")

        s1_res = score_s1_checkpoint(
            g_check.get("s1") if isinstance(g_check.get("s1"), dict) else {"status": "not_applicable", "reason": "missing_s1"},
            candidate_final_ax,
            capture_status=capture_status,
            role_equivalence=role_equivalence,
            normalization=normalization,
            brand_tokens=brand_tokens or None,
        )
        u1_res = score_u1_checkpoint(
            g_check.get("u1") if isinstance(g_check.get("u1"), dict) else {"status": "not_applicable", "reason": "missing_u1"},
            cand_u1_cp,
            artifacts_dir=artifacts_dir,
            gold_cp=g_check,
            gold_dir=gold_dir,
            candidate_before_ax=candidate_before_ax,
            candidate_final_ax=candidate_final_ax,
            strict_candidate_dir=strict_dir,
            case_id=strict_case_id,
            normalization=normalization,
            allow_predicate_fallback=not is_ui_suite_check,
        )
        u2_res = score_u2_checkpoint(
            g_check.get("u2") if isinstance(g_check.get("u2"), dict) else {"status": "not_applicable", "reason": "missing_u2"},
            cand_images,
            gold_dir=gold_dir,
            artifacts_dir=artifacts_dir,
            capture_status=capture_status,
            u2_config=u2_config,
            lpips_fn=lpips_fn,
            strict_candidate_dir=strict_dir,
            case_id=strict_case_id,
        )

        checkpoint_results.append({
            "id": check_id,
            "case_id": case_id,
            "metric": metric,
            "label": label,
            "capture_status": capture_status,
            "S1": s1_res,
            "U1": u1_res,
            "U2": u2_res,
        })

    return _finalize_ui_metrics_summary(checkpoint_results, u2_config, schema_version=2)
