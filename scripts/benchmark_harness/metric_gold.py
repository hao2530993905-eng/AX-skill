"""Independent, executable v2 metric-cases Gold catalogs anchored to verified reference_b."""
from __future__ import annotations

import ast
import copy
import math
import re
import shutil
import unicodedata
import uuid
import zipfile
from pathlib import Path

from .core import digest, inventory, now, read_json, relative_file, require, sha256, write_json
from .rules import ROLE_GROUPS, SUPPORTED_ROLE_EQUIVALENCES
from .ui_scoring import (
    S1_MODE,
    S1_SCHEMA_VERSION,
    U2_FORMULA_VERSION,
    U2_NORMALIZATION,
    U2_WEIGHTS,
    UI_CHECKS_FORMAT,
    UI_CHECKS_SCHEMA_VERSION,
    UI_SUITE_METRIC,
    _ax_semantic_digest,
    _split_brand_tokens,
    default_u2_config,
    extract_s1_assertions,
    validate_normalization_config,
    validate_ui_checks_v2,
)

SCHEMA_VERSION = 2
FORMAT = "metric-cases"
DEFAULT_VERSION = "v1"
BUSINESS_METRIC_NAMES = ("F1", "F2", "D1", "D3", "D4")
METRIC_NAMES = BUSINESS_METRIC_NAMES
ALL_CATALOG_METRICS = (*BUSINESS_METRIC_NAMES, UI_SUITE_METRIC)
DEFAULT_MINIMUMS = {"F1": 250, "F2": 80, "D1": 150, "D3": 150, "D4": 40}
MINIMUM_SAFETY_FLOORS = {"F1": 10, "F2": 5, "D1": 10, "D3": 10, "D4": 5}
DEFAULT_UI_MINIMUM = 10
UI_MINIMUM_SAFETY_FLOOR = 3
UI_SUITE_EVIDENCE_SUBDIR = "UI_suite"
MINIMUMS = DEFAULT_MINIMUMS
STATUSES = ("passed", "failed", "blocked", "invalid", "skipped", "not_evaluated")


def is_ui_suite_metric(metric: str) -> bool:
    return metric == UI_SUITE_METRIC


def metric_evidence_subdir(metric: str) -> str:
    """Return case-safe evidence/<subdir> name (`UI_suite` for `UI` to avoid macOS APFS collision with `evidence/ui`)."""
    require(metric in ALL_CATALOG_METRICS, f"未知指标：{metric}")
    return UI_SUITE_EVIDENCE_SUBDIR if metric == UI_SUITE_METRIC else metric

DATA_INTERFACES_FILENAME = "data-interfaces.json"
DATA_INTERFACES_SCHEMA_VERSION = 1
DATA_INTERFACE_ENTRYPOINT_KINDS = frozenset({
    "cli",
    "http",
    "ipc",
    "applescript",
    "python",
    "library",
    "url_scheme",
    "other",
})
DATA_INTERFACE_CATEGORIES = frozenset({"read", "write", "settings", "export", "import"})
DATA_INTERFACE_ENVELOPE_FORMATS = frozenset({"json", "jsonl", "text", "xml", "plist", "binary", "custom"})
DATA_INTERFACE_PARAM_TYPES = frozenset({
    "string",
    "integer",
    "number",
    "boolean",
    "array",
    "object",
    "path",
    "null",
    "any",
})
MIN_RATIONALE_NON_WS_CHARS = 8
_TRIVIAL_RATIONALE_TOKENS = frozenset({
    "ok",
    "yes",
    "no",
    "none",
    "null",
    "na",
    "n/a",
    "tbd",
    "todo",
    "fixme",
    "custom",
    "test",
    "testing",
    "reason",
    "small",
    "shrink",
    "reduced",
    "minimal",
    "less",
    "skip",
    "default",
    "无",
    "略",
    "省略",
    "精简",
    "自定义",
    "测试",
    "原因",
})

_SUITE_EXCLUDE_NAMES = frozenset({".DS_Store", "__pycache__", ".pytest_cache"})
_PACKAGE_EXCLUDE_NAMES = frozenset({".DS_Store", ".gold.lock", "__pycache__", ".pytest_cache"})

_GUI_FIXTURE_NAMES = frozenset({
    "launch_app",
    "app_process",
    "ax",
    "ax_for",
    "dump_ax_snapshot",
    "capture_ui_checkpoint",
    "window_screenshot",
})
_APP_LAUNCH_FIXTURE_NAMES = frozenset({
    "launch_app",
    "app_process",
    "ax",
    "ax_for",
    "dump_ax_snapshot",
})
_GUI_CALL_NAMES = frozenset({
    "launch_app",
    "ax_for",
    "dump_ax_snapshot",
    "capture_ui_checkpoint",
    "AXHelper",
})
_GUI_ATTR_CALLS = frozenset({
    "dump_snapshot",
    "wait_for",
    "click",
    "press",
    "type_text",
})
_CLI_SUBPROCESS_ATTRS = frozenset({"run", "Popen", "check_output", "check_call", "call"})
_CLI_NAME_PATTERN = re.compile(
    r"(?:^|_)(?:cli|headless|rpc|sqlite|data_interface|api_client)(?:$|_)",
    re.IGNORECASE,
)
_POLLING_NAME_TOKENS = ("wait_for", "eventually", "wait_until", "poll", "retry")
_TYPE_GENERIC_RE = re.compile(r"^(?:array|list|dict|map)(?:\[[^\[\]]+\]|<[^<>]+>)?$")


def identifier(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value),
        "ID 须为稳定的 ASCII 字母、数字、点、下划线或横线",
    )
    return value


def normalized(value):
    if isinstance(value, str):
        return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip().casefold()
    if isinstance(value, list):
        return [normalized(v) for v in value]
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in value.items()}
    return value


def semantic_key(case):
    # Names, metric labels, historical references and test filenames do not create
    # a new evaluation. F2 may reuse F1 actions but must assess a distinct workflow.
    checks = [normalized({"claim": c["claim"], "expected": c["expected"]}) for c in case["checks"]]
    steps = [
        normalized({"f1_id": s["f1_id"], "action": s["action"]}) if isinstance(s, dict) else normalized(s)
        for s in case["steps"]
    ]
    return digest({
        "preconditions": sorted(normalized(case["preconditions"])),
        "steps": steps,
        "checks": sorted(checks, key=digest),
    })


def _validate_meaningful_rationale(value, field_name: str) -> str:
    require(isinstance(value, str) and bool(value.strip()), f"{field_name} 须为非空字符串")
    cleaned = re.sub(r"\s+", " ", value).strip()
    require(
        cleaned.casefold() not in _TRIVIAL_RATIONALE_TOKENS,
        f"{field_name} 不能使用空泛占位文本（{cleaned!r}），须说明具体能力边界或工程依据",
    )
    compact = re.sub(r"\s+", "", cleaned)
    require(
        len(compact) >= MIN_RATIONALE_NON_WS_CHARS,
        f"{field_name} 过于简略（至少需要 {MIN_RATIONALE_NON_WS_CHARS} 个非空白字符，说明具体依据）",
    )
    word_chars = [ch for ch in compact if ch.isalnum()]
    require(
        len(set(word_chars)) >= 3,
        f"{field_name} 须包含有效说明文本，禁止重复字符或无意义符号",
    )
    return cleaned


def _validate_type_expr(raw_type, label: str) -> str:
    require(isinstance(raw_type, str) and bool(raw_type.strip()), f"{label} 须为非空类型说明")
    cleaned = raw_type.strip()
    parts = [part.strip() for part in cleaned.split("|")]
    require(all(bool(part) for part in parts), f"{label} 类型表达式无效：{raw_type!r}")
    for part in parts:
        lower = part.lower()
        require(
            lower in DATA_INTERFACE_PARAM_TYPES or bool(_TYPE_GENERIC_RE.fullmatch(lower)),
            f"{label} 使用了不支持的类型名：{part!r}（支持：{', '.join(sorted(DATA_INTERFACE_PARAM_TYPES))} 或联合类型）",
        )
    return cleaned


def validate_data_interfaces(document) -> dict:
    """Validate project root / Gold `data-interfaces.json` public data contract."""
    require(isinstance(document, dict), "data-interfaces.json 须为 JSON 对象")
    require(
        type(document.get("schema_version")) is int
        and document["schema_version"] == DATA_INTERFACES_SCHEMA_VERSION,
        f"data-interfaces.json schema_version 须为 {DATA_INTERFACES_SCHEMA_VERSION}",
    )
    iface_ver = document.get("interface_version")
    require(
        isinstance(iface_ver, str) and bool(iface_ver.strip()),
        "data-interfaces.json 须声明非空字符串 interface_version",
    )
    not_applicable = document.get("not_applicable", False)
    require(isinstance(not_applicable, bool), "data-interfaces.json not_applicable 须为布尔值")
    if not_applicable:
        _validate_meaningful_rationale(
            document.get("not_applicable_reason"),
            "data-interfaces.json not_applicable_reason",
        )
        interfaces = document.get("interfaces", [])
        require(
            isinstance(interfaces, list) and len(interfaces) == 0,
            "data-interfaces.json 标为 not_applicable 时 interfaces 须为空数组",
        )
        return document

    persistence_mode = document.get("persistence_mode", "persistent_storage")
    require(
        persistence_mode == "persistent_storage",
        "data-interfaces.json persistence_mode 须为 'persistent_storage'（须查询持久化存储，排除内存/应用层缓存）",
    )

    entrypoints = document.get("entrypoints")
    require(
        isinstance(entrypoints, list) and len(entrypoints) > 0,
        "data-interfaces.json 须声明非空 entrypoints 数组",
    )
    entrypoint_ids: set[str] = set()
    for ep in entrypoints:
        require(isinstance(ep, dict), "data-interfaces.json entrypoints 条目须为对象")
        ep_id = identifier(ep.get("id"))
        require(ep_id not in entrypoint_ids, f"data-interfaces.json 存在重复 entrypoint id：{ep_id}")
        entrypoint_ids.add(ep_id)
        require(
            ep.get("kind") in DATA_INTERFACE_ENTRYPOINT_KINDS,
            f"entrypoint {ep_id} kind 无效：{ep.get('kind')!r}（可选：{', '.join(sorted(DATA_INTERFACE_ENTRYPOINT_KINDS))}）",
        )
        require(
            isinstance(ep.get("invocation"), str) and bool(ep["invocation"].strip()),
            f"entrypoint {ep_id} 须声明非空 invocation",
        )
        if "description" in ep and ep["description"] is not None:
            require(isinstance(ep["description"], str), f"entrypoint {ep_id}.description 须为字符串")

    envelope = document.get("response_envelope")
    require(isinstance(envelope, dict), "data-interfaces.json 须声明 response_envelope 响应结构对象")
    env_fmt = envelope.get("format")
    require(
        isinstance(env_fmt, str) and env_fmt in DATA_INTERFACE_ENVELOPE_FORMATS,
        f"response_envelope.format 无效：{env_fmt!r}（可选：{', '.join(sorted(DATA_INTERFACE_ENVELOPE_FORMATS))}）",
    )
    env_fields = envelope.get("fields")
    if env_fields is not None:
        require(
            isinstance(env_fields, dict) and len(env_fields) > 0,
            "response_envelope.fields 须为非空字段类型映射",
        )
        for fk, fv in env_fields.items():
            require(isinstance(fk, str) and bool(fk.strip()), "response_envelope.fields 键名须为非空字符串")
            _validate_type_expr(fv, f"response_envelope.fields[{fk}]")
    named_env_keys = {}
    for key in ("ok_field", "data_field", "error_field"):
        if key in envelope and envelope[key] is not None:
            require(
                isinstance(envelope[key], str) and bool(envelope[key].strip()),
                f"response_envelope.{key} 须为非空字符串",
            )
            named_env_keys[key] = envelope[key].strip()
    if env_fmt in {"json", "jsonl"}:
        require(
            bool(env_fields) or ("ok_field" in named_env_keys and "data_field" in named_env_keys),
            "JSON/JSONL response_envelope 须声明非空 fields 或同时声明 ok_field 与 data_field",
        )

    format_enums = document.get("format_enums", {})
    require(isinstance(format_enums, dict), "data-interfaces.json format_enums 须为对象")
    for enum_name, values in format_enums.items():
        require(isinstance(enum_name, str) and bool(enum_name.strip()), "format_enums 键名须为非空字符串")
        require(
            isinstance(values, list)
            and len(values) > 0
            and all(isinstance(v, str) and bool(v.strip()) for v in values),
            f"format_enums[{enum_name}] 须为非空字符串数组",
        )
        require(len(set(values)) == len(values), f"format_enums[{enum_name}] 包含重复枚举值")

    settings_keys = document.get("settings_keys", {})
    require(isinstance(settings_keys, dict), "data-interfaces.json settings_keys 须为对象")
    for key_name, spec in settings_keys.items():
        require(isinstance(key_name, str) and bool(key_name.strip()), "settings_keys 键名须为非空字符串")
        require(isinstance(spec, dict), f"settings_keys[{key_name}] 须为对象")
        _validate_type_expr(spec.get("type"), f"settings_keys[{key_name}].type")
        if "enum" in spec and spec["enum"] is not None:
            enum_vals = spec["enum"]
            require(
                isinstance(enum_vals, list) and len(enum_vals) > 0,
                f"settings_keys[{key_name}].enum 须为非空数组",
            )
            enum_digests = [digest(v) for v in enum_vals]
            require(
                len(set(enum_digests)) == len(enum_digests),
                f"settings_keys[{key_name}].enum 包含重复值",
            )

    interfaces = document.get("interfaces")
    require(
        isinstance(interfaces, list) and len(interfaces) > 0,
        "data-interfaces.json 须声明非空 interfaces 数组",
    )
    seen_names: set[str] = set()
    categories_seen: set[str] = set()
    for iface in interfaces:
        require(isinstance(iface, dict), "data-interfaces.json interfaces 条目须为对象")
        name = identifier(iface.get("name"))
        require(name not in seen_names, f"data-interfaces.json 存在重复接口名：{name}")
        seen_names.add(name)
        cat = iface.get("category")
        require(
            cat in DATA_INTERFACE_CATEGORIES,
            f"接口 {name} category 无效：{cat!r}（可选：{', '.join(sorted(DATA_INTERFACE_CATEGORIES))}）",
        )
        categories_seen.add(cat)
        ep_ref = iface.get("entrypoint")
        require(
            isinstance(ep_ref, str) and ep_ref in entrypoint_ids,
            f"接口 {name} 引用了未声明的 entrypoint：{ep_ref!r}",
        )
        require(
            isinstance(iface.get("invocation"), str) and bool(iface["invocation"].strip()),
            f"接口 {name} 须声明非空 invocation",
        )
        storage_backed = iface.get("storage_backed", cat == "read")
        require(isinstance(storage_backed, bool), f"接口 {name} storage_backed 须为布尔值")
        if cat == "read":
            require(
                storage_backed is True,
                f"只读数据接口 {name} 的 storage_backed 必须为 true（须读取持久化存储，排除应用层缓存）",
            )
        params = iface.get("parameters", [])
        require(isinstance(params, list), f"接口 {name} parameters 须为数组")
        param_names: set[str] = set()
        for param in params:
            require(isinstance(param, dict), f"接口 {name} parameters 条目须为对象")
            pname = param.get("name")
            require(isinstance(pname, str) and bool(pname.strip()), f"接口 {name} 参数须声明非空 name")
            require(pname not in param_names, f"接口 {name} 存在重复参数：{pname}")
            param_names.add(pname)
            _validate_type_expr(param.get("type"), f"接口 {name} 参数 {pname}.type")
            if "required" in param:
                require(isinstance(param["required"], bool), f"接口 {name} 参数 {pname}.required 须为布尔值")
            has_enum = False
            enum_ref = param.get("enum_ref")
            if enum_ref is not None:
                require(
                    isinstance(enum_ref, str) and enum_ref in format_enums,
                    f"接口 {name} 参数 {pname} 引用了未定义的 format_enums：{enum_ref!r}",
                )
                has_enum = True
            if "enum" in param and param["enum"] is not None:
                p_enum = param["enum"]
                require(
                    isinstance(p_enum, list) and len(p_enum) > 0,
                    f"接口 {name} 参数 {pname}.enum 须为非空数组",
                )
                p_digests = [digest(v) for v in p_enum]
                require(
                    len(set(p_digests)) == len(p_digests),
                    f"接口 {name} 参数 {pname}.enum 包含重复值",
                )
                if enum_ref is not None:
                    allowed = set(format_enums[enum_ref])
                    require(
                        all(v in allowed for v in p_enum),
                        f"接口 {name} 参数 {pname}.enum 包含不在 format_enums[{enum_ref!r}] 中的值",
                    )
                has_enum = True
            if cat in {"export", "import"} and pname.strip().lower() in {
                "format",
                "fmt",
                "export_format",
                "import_format",
            }:
                require(
                    has_enum,
                    f"接口 {name} ({cat}) 的格式参数 {pname} 须声明 enum 或 enum_ref（确保跨实现格式枚举一致）",
                )
        returns = iface.get("returns")
        require(isinstance(returns, dict), f"接口 {name} 须声明 returns 对象")
        ret_type = _validate_type_expr(returns.get("type"), f"接口 {name}.returns.type")
        ret_fields = returns.get("fields")
        if ret_type.lower() == "object" or ret_fields is not None:
            require(
                isinstance(ret_fields, dict) and len(ret_fields) > 0,
                f"接口 {name}.returns.fields 须为非空字段类型映射",
            )
            for fk, fv in ret_fields.items():
                require(isinstance(fk, str) and bool(fk.strip()), f"接口 {name}.returns.fields 键名须为非空字符串")
                _validate_type_expr(fv, f"接口 {name}.returns.fields[{fk}]")

    require(
        "read" in categories_seen,
        "data-interfaces.json 至少须声明 1 个 category='read' 的持久化数据查询接口",
    )
    if "settings" in categories_seen:
        require(
            bool(settings_keys),
            "声明了 category='settings' 接口时，data-interfaces.json 须提供非空 settings_keys 键名与类型定义",
        )
    return document


def load_and_validate_data_interfaces(path: Path | str) -> dict:
    doc = read_json(Path(path))
    return validate_data_interfaces(doc)


def minimums_below_floor(
    minimums: dict[str, int],
    per_metric_reasons: dict[str, str] | None = None,
) -> dict[str, dict]:
    reasons = per_metric_reasons if isinstance(per_metric_reasons, dict) else {}
    below = {
        m: {
            "actual": minimums[m],
            "floor": MINIMUM_SAFETY_FLOORS[m],
            "default": DEFAULT_MINIMUMS[m],
            "has_per_metric_reason": m in reasons,
        }
        for m in BUSINESS_METRIC_NAMES
        if minimums[m] < MINIMUM_SAFETY_FLOORS[m]
    }
    if UI_SUITE_METRIC in minimums and minimums[UI_SUITE_METRIC] < UI_MINIMUM_SAFETY_FLOOR:
        below[UI_SUITE_METRIC] = {
            "actual": minimums[UI_SUITE_METRIC],
            "floor": UI_MINIMUM_SAFETY_FLOOR,
            "default": DEFAULT_UI_MINIMUM,
            "has_per_metric_reason": UI_SUITE_METRIC in reasons,
        }
    return below


def validate_minimums(
    minimums,
    minimums_reason=None,
    *,
    per_metric_reasons=None,
    project_binding=None,
    enforce_floors: bool = False,
    check_reason: bool = True,
):
    require(
        isinstance(minimums, dict)
        and set(BUSINESS_METRIC_NAMES) <= set(minimums) <= set(ALL_CATALOG_METRICS),
        "minimums 须包含 F1/F2/D1/D3/D4 五个业务指标键（可额外包含可选 UI 指标键）",
    )
    ordered_keys = (
        (*BUSINESS_METRIC_NAMES, UI_SUITE_METRIC)
        if UI_SUITE_METRIC in minimums
        else BUSINESS_METRIC_NAMES
    )
    for metric in ordered_keys:
        val = minimums[metric]
        require(type(val) is int and val >= 1, f"minimums[{metric}] 须为正整数")
    cleaned = {metric: minimums[metric] for metric in ordered_keys}
    biz_cleaned = {metric: cleaned[metric] for metric in BUSINESS_METRIC_NAMES}
    ui_below_default = (
        UI_SUITE_METRIC in cleaned and cleaned[UI_SUITE_METRIC] < DEFAULT_UI_MINIMUM
    )

    cleaned_per_metric: dict[str, str] = {}
    if per_metric_reasons is not None:
        require(
            isinstance(per_metric_reasons, dict),
            "minimums_per_metric_reasons 须为按指标键映射的对象",
        )
        for mk, mv in per_metric_reasons.items():
            require(mk in ALL_CATALOG_METRICS, f"minimums_per_metric_reasons 包含未知指标：{mk}")
            cleaned_per_metric[mk] = _validate_meaningful_rationale(
                mv,
                f"minimums_per_metric_reasons[{mk}]",
            )

    if biz_cleaned != DEFAULT_MINIMUMS:
        if check_reason:
            _validate_meaningful_rationale(
                minimums_reason,
                "自定义指标最低数量（偏离默认 250/80/150/150/40）的 minimums_reason",
            )
    elif ui_below_default:
        if check_reason:
            if _clean_reason(minimums_reason) is not None:
                _validate_meaningful_rationale(
                    minimums_reason,
                    f"自定义 UI 指标最低数量（低于默认 {DEFAULT_UI_MINIMUM}）的 minimums_reason",
                )
            elif UI_SUITE_METRIC not in cleaned_per_metric:
                require(
                    False,
                    f"将 UI 最低数量设为 {cleaned[UI_SUITE_METRIC]}（低于默认 {DEFAULT_UI_MINIMUM}）时，"
                    "须提供具体有效的 minimums_reason 或 minimums_per_metric_reasons['UI']",
                )
    elif minimums_reason is not None:
        require(isinstance(minimums_reason, str), "minimums_reason 须为字符串或 null")

    if isinstance(project_binding, dict):
        scope = project_binding.get("scope") if isinstance(project_binding.get("scope"), dict) else {}
        workflow_ids = scope.get("workflow_ids") if isinstance(scope.get("workflow_ids"), list) else []
        feature_ids = scope.get("feature_ids") if isinstance(scope.get("feature_ids"), list) else []
        wf_count = len(workflow_ids)
        feat_count = len(feature_ids)
        if wf_count >= MINIMUM_SAFETY_FLOORS["F2"]:
            require(
                cleaned["F2"] >= MINIMUM_SAFETY_FLOORS["F2"],
                f"项目已确认范围包含 {wf_count} 个工作流（>={MINIMUM_SAFETY_FLOORS['F2']}），"
                f"禁止将 F2 最低数量压缩至 {cleaned['F2']}（安全下限：{MINIMUM_SAFETY_FLOORS['F2']}）",
            )
        if feat_count >= MINIMUM_SAFETY_FLOORS["F1"]:
            require(
                cleaned["F1"] >= MINIMUM_SAFETY_FLOORS["F1"],
                f"项目已确认范围包含 {feat_count} 个功能（>={MINIMUM_SAFETY_FLOORS['F1']}），"
                f"禁止将 F1 最低数量压缩至 {cleaned['F1']}（安全下限：{MINIMUM_SAFETY_FLOORS['F1']}）",
            )
        if feat_count >= 5:
            for metric in BUSINESS_METRIC_NAMES:
                if cleaned[metric] < MINIMUM_SAFETY_FLOORS[metric]:
                    require(
                        metric in cleaned_per_metric,
                        f"项目包含 {feat_count} 个已确认功能，将 {metric} 最低数量压缩至安全下限 "
                        f"{MINIMUM_SAFETY_FLOORS[metric]} 以下（当前：{cleaned[metric]}）时，"
                        f"须提供 minimums_per_metric_reasons[{metric!r}] 逐指标具体说明",
                    )
            if UI_SUITE_METRIC in cleaned and cleaned[UI_SUITE_METRIC] < UI_MINIMUM_SAFETY_FLOOR:
                require(
                    UI_SUITE_METRIC in cleaned_per_metric,
                    f"项目包含 {feat_count} 个已确认功能，将 UI 最低数量压缩至安全下限 "
                    f"{UI_MINIMUM_SAFETY_FLOOR} 以下（当前：{cleaned[UI_SUITE_METRIC]}）时，"
                    "须提供 minimums_per_metric_reasons['UI'] 逐指标具体说明",
                )
            for metric in ("D1", "D3"):
                half_default = DEFAULT_MINIMUMS[metric] // 2
                if cleaned[metric] < half_default:
                    dim_label = "持久化与恢复维度" if metric == "D1" else "数据完整性与关系维度"
                    require(
                        metric in cleaned_per_metric,
                        f"项目包含 {feat_count} 个已确认功能，将 {metric} 最低数量压缩至默认值 50%（{half_default}）以下"
                        f"（当前：{cleaned[metric]}，默认：{DEFAULT_MINIMUMS[metric]}，安全下限：{MINIMUM_SAFETY_FLOORS[metric]}）时，"
                        f"须提供 minimums_per_metric_reasons[{metric!r}] 说明精简后仍如何完整覆盖{dim_label}",
                    )

    if enforce_floors:
        for metric in BUSINESS_METRIC_NAMES:
            if cleaned[metric] < MINIMUM_SAFETY_FLOORS[metric]:
                require(
                    metric in cleaned_per_metric,
                    f"将 {metric} 最低数量压缩至安全下限 {MINIMUM_SAFETY_FLOORS[metric]} 以下"
                    f"（当前：{cleaned[metric]}）须提供 minimums_per_metric_reasons[{metric!r}] 逐指标具体说明",
                )
        if UI_SUITE_METRIC in cleaned and cleaned[UI_SUITE_METRIC] < UI_MINIMUM_SAFETY_FLOOR:
            require(
                UI_SUITE_METRIC in cleaned_per_metric,
                f"将 UI 最低数量压缩至安全下限 {UI_MINIMUM_SAFETY_FLOOR} 以下"
                f"（当前：{cleaned[UI_SUITE_METRIC]}）须提供 minimums_per_metric_reasons['UI'] 逐指标具体说明",
            )
    return cleaned


def _clean_per_metric_reasons(per_metric_reasons) -> dict[str, str]:
    if not isinstance(per_metric_reasons, dict):
        return {}
    return {
        k: _clean_reason(v)
        for k, v in per_metric_reasons.items()
        if k in ALL_CATALOG_METRICS and _clean_reason(v) is not None
    }


def _clean_reason(reason):
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    return None


def _merge_brand_tokens(*sources):
    raw = []
    for source in sources:
        if isinstance(source, (list, tuple)):
            raw.extend(item for item in source if isinstance(item, str) and item.strip())
        elif isinstance(source, dict):
            for key in ("display_name", "bundle_name", "name", "bundle_id"):
                val = source.get(key)
                if isinstance(val, str) and val.strip():
                    raw.append(val.strip())
            for path_key in ("path", "app_path"):
                raw_path = source.get(path_key)
                if isinstance(raw_path, str) and raw_path.strip():
                    p = Path(raw_path)
                    if p.suffix == ".app" and p.stem:
                        raw.append(p.stem)
    sorted_tokens, _, _ = _split_brand_tokens(raw)
    return list(sorted_tokens)


def _validate_lexical_relative_path(relative: str) -> str:
    """Validate a package-relative POSIX path lexically without probing host CWD."""
    require(
        isinstance(relative, str) and bool(relative) and "\x00" not in relative,
        "须使用包内相对路径",
    )
    require(
        not relative.startswith("/")
        and not relative.startswith("\\")
        and "\\" not in relative
        and not Path(relative).is_absolute()
        and not re.match(r"^[A-Za-z]:", relative),
        "须使用包内相对路径",
    )
    segments = relative.split("/")
    require(
        all(seg and seg not in {".", ".."} for seg in segments),
        "文件引用越界或包含无效路径段",
    )
    return relative


def validate_case(case, metric):
    require(isinstance(case, dict), "case 须为 JSON 对象")
    identifier(case.get("id"))
    require(
        case.get("metric", metric) == metric and "metrics" not in case,
        "一条用例只归属一个指标，禁止通过多标签重复计数",
    )
    require(isinstance(case.get("goal"), str) and case["goal"].strip(), "用例须说明独立评测目标 goal")
    require(
        isinstance(case.get("preconditions"), list)
        and all(isinstance(p, str) and p.strip() for p in case["preconditions"]),
        "preconditions 须为文本数组，可为空",
    )
    require(isinstance(case.get("steps"), list) and case["steps"], "用例须说明实际操作 steps")
    require(isinstance(case.get("checks"), list) and case["checks"], "用例须有自身的业务检查 checks")
    require(
        all(
            isinstance(c, dict) and isinstance(c.get("claim"), str) and c["claim"].strip() and "expected" in c
            for c in case["checks"]
        ),
        "每条 check 须有 claim 与 expected",
    )
    require(isinstance(case.get("references", []), list), "references 须为可选参考资料数组")
    timeout = case.get("timeout", 120)
    require(type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0, "timeout 须为有限正数")
    test = case.get("test")
    require(isinstance(test, str) and "::" in test, "test 须为独立 pytest 节点：tests/test_file.py::test_name")
    file, *nodes = test.split("::")
    _validate_lexical_relative_path(file)
    require(
        file.endswith(".py") and bool(nodes) and all(re.fullmatch(r"[A-Za-z_]\w*", n) for n in nodes),
        "test 须引用单个未参数化的 pytest 函数或方法；每项有独立目标",
    )
    if metric == "F2":
        require(case.get("continuous") is True, "F2 须声明 continuous: true，在同一实例连续执行")
        require(
            all(
                isinstance(s, dict) and s.get("f1_id") and isinstance(s.get("action"), str) and s["action"].strip()
                for s in case["steps"]
            ),
            "F2 每步须有 f1_id 与具体 action",
        )
        require(len({s["f1_id"] for s in case["steps"]}) >= 2, "F2 须组合至少两个不同 F1 功能")
    else:
        require(all(isinstance(s, str) and s.strip() for s in case["steps"]), "steps 须为非空操作说明")


def validate_catalogs(catalogs, *, minimums=None, complete=False, bind_f1=False):
    if minimums is None:
        eff_minimums = dict(DEFAULT_MINIMUMS)
        if UI_SUITE_METRIC in catalogs:
            eff_minimums[UI_SUITE_METRIC] = DEFAULT_UI_MINIMUM
    else:
        eff_minimums = validate_minimums(minimums, check_reason=False)
        if UI_SUITE_METRIC in catalogs and UI_SUITE_METRIC not in eff_minimums:
            eff_minimums[UI_SUITE_METRIC] = DEFAULT_UI_MINIMUM
    ids, semantic, tests = {}, {}, {}
    for metric, catalog in catalogs.items():
        require(metric in ALL_CATALOG_METRICS and catalog.get("metric") == metric, "未知指标或指标文件错位")
        require(
            catalog.get("schema_version") == SCHEMA_VERSION and isinstance(catalog.get("cases"), list),
            "指标目录版本或 cases 无效",
        )
        for case in catalog["cases"]:
            validate_case(case, metric)
            owner = f"{metric}/{case['id']}"
            for key, mapping, label in (
                (case["id"], ids, "用例 ID"),
                (semantic_key(case), semantic, "操作与断言内容"),
                (case["test"], tests, "pytest 节点"),
            ):
                require(key not in mapping, f"重复{label}：{owner} 与 {mapping.get(key)}")
                mapping[key] = owner
    if bind_f1 and "F2" in catalogs:
        f1_ids = {case["id"] for case in catalogs.get("F1", {}).get("cases", [])}
        for case in catalogs["F2"]["cases"]:
            missing = {s["f1_id"] for s in case["steps"]} - f1_ids
            require(not missing, f"F2 {case['id']} 引用未生成的 F1：{sorted(missing)}")
    shortage_metrics = (
        ALL_CATALOG_METRICS
        if (UI_SUITE_METRIC in catalogs or UI_SUITE_METRIC in eff_minimums)
        else BUSINESS_METRIC_NAMES
    )
    shortages = {
        m: max(0, eff_minimums[m] - len(catalogs.get(m, {}).get("cases", [])))
        for m in shortage_metrics
    }
    if complete:
        require(not any(shortages.values()), f"Gold 数量不足：{shortages}；禁止复制、拆分同义断言凑数")
    return shortages


def _has_parametrize_decorator(node) -> bool:
    for dec in getattr(node, "decorator_list", ()):
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr == "parametrize":
            return True
        if isinstance(target, ast.Name) and target.id == "parametrize":
            return True
    return False


_AX_QUERY_METHODS = frozenset({"find", "find_text_elements", "get"})
_AX_SNAPSHOT_SUFFIXES = (
    "_snapshot",
    "_snap",
    "_doc",
    "_tree",
    "_json",
    "_data",
    "_dict",
    "_dump",
    "_node",
    "_nodes",
    "_root",
    "_roots",
    "_meta",
    "_info",
    "_result",
    "_results",
    "_entry",
    "_entries",
    "_state",
    "_path",
    "_file",
    "_before",
    "_after",
    "_ref",
    "_item",
    "_items",
    "_payload",
    "_capture",
    "_captures",
)
_AX_SNAPSHOT_PREFIXES = (
    "before_",
    "after_",
    "initial_",
    "final_",
    "prev_",
    "previous_",
    "ref_",
    "reference_",
    "cand_",
    "candidate_",
    "raw_",
    "staged_",
    "s_",
    "cur_",
    "current_",
    "expected_",
    "actual_",
    "old_",
    "new_",
)
_MUTATING_CONTAINER_METHODS = frozenset({"append", "extend", "add", "update", "insert"})


def _looks_like_ax_var(name: str) -> bool:
    lower = name.lower()
    if lower in {"ax", "ax_helper"}:
        return True
    if lower.startswith("ax_") and not any(lower.endswith(suffix) for suffix in _AX_SNAPSHOT_SUFFIXES):
        return True
    if lower.endswith("_ax") and not any(lower.startswith(prefix) for prefix in _AX_SNAPSHOT_PREFIXES):
        return True
    return False


def _call_name_parts(call: ast.Call) -> tuple[str | None, str | None]:
    fn = call.func
    if isinstance(fn, ast.Name):
        return None, fn.id
    if isinstance(fn, ast.Attribute):
        owner = fn.value.id if isinstance(fn.value, ast.Name) else None
        return owner, fn.attr
    return None, None


def _is_polling_call(call: ast.Call) -> bool:
    _, attr = _call_name_parts(call)
    if not attr:
        return False
    lower = attr.lower()
    return any(tok in lower for tok in _POLLING_NAME_TOKENS)


def _assigned_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_assigned_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _assigned_names(target.value)
    return []


def _is_ax_query_call(call: ast.Call, ax_vars: set[str], non_ax_vars: set[str]) -> bool:
    if not isinstance(call.func, ast.Attribute) or call.func.attr not in _AX_QUERY_METHODS:
        return False
    recv = call.func.value
    if isinstance(recv, ast.Name):
        if recv.id in non_ax_vars:
            return False
        return recv.id in ax_vars or _looks_like_ax_var(recv.id)
    if isinstance(recv, ast.Call):
        _, fn_name = _call_name_parts(recv)
        return fn_name in {"ax_for", "AXHelper"}
    return False


def _is_ax_find_call(call: ast.Call, ax_vars: set[str]) -> bool:
    return _is_ax_query_call(call, ax_vars, set())


def _is_single_shot_ax_call(
    call: ast.Call,
    ax_vars: set[str],
    non_ax_vars: set[str],
    single_shot_helpers: set[str],
) -> bool:
    if _is_ax_query_call(call, ax_vars, non_ax_vars):
        return True
    owner, attr = _call_name_parts(call)
    return owner is None and attr in single_shot_helpers


def _iter_unpolled_expr_nodes(node: ast.AST):
    """Yield AST nodes in an expression, skipping deferred lambdas inside polling calls."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    yield node
    if isinstance(node, ast.Call) and _is_polling_call(node):
        yield from _iter_unpolled_expr_nodes(node.func)
        for arg in node.args:
            if not isinstance(arg, ast.Lambda):
                yield from _iter_unpolled_expr_nodes(arg)
        for kw in node.keywords:
            if not isinstance(kw.value, ast.Lambda):
                yield from _iter_unpolled_expr_nodes(kw.value)
        return
    for child in ast.iter_child_nodes(node):
        yield from _iter_unpolled_expr_nodes(child)


def _find_hardcoded_state_changed_true(func_node: ast.AST) -> list[int]:
    """Return line numbers of `capture_ui_checkpoint(..., state_changed=True)` calls."""
    const_true_vars: set[str] = set()
    reassigned_non_true: set[str] = set()
    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            var_name = node.targets[0].id
            if isinstance(node.value, ast.Constant) and node.value.value is True:
                const_true_vars.add(var_name)
            else:
                reassigned_non_true.add(var_name)
    always_true_vars = const_true_vars - reassigned_non_true

    bad_lines: list[int] = []
    for node in ast.walk(func_node):
        if not isinstance(node, ast.Call):
            continue
        _, fn_name = _call_name_parts(node)
        if fn_name != "capture_ui_checkpoint":
            continue
        for kw in node.keywords:
            if kw.arg != "state_changed":
                continue
            if isinstance(kw.value, ast.Constant) and kw.value.value is True:
                bad_lines.append(getattr(node, "lineno", 0))
            elif isinstance(kw.value, ast.Name) and kw.value.id in always_true_vars:
                bad_lines.append(getattr(node, "lineno", 0))
    return bad_lines


def _expr_contains_single_shot_ax_query(
    expr: ast.AST,
    ax_vars: set[str],
    non_ax_vars: set[str],
    single_shot_helpers: set[str],
) -> bool:
    for sub in _iter_unpolled_expr_nodes(expr):
        if isinstance(sub, ast.Call) and _is_single_shot_ax_call(
            sub, ax_vars, non_ax_vars, single_shot_helpers
        ):
            return True
    return False


def _expr_contains_ax_find(expr: ast.AST, ax_vars: set[str]) -> bool:
    return _expr_contains_single_shot_ax_query(expr, ax_vars, set(), set())


def _expr_uses_single_shot_var(expr: ast.AST, tracked_vars: set[str]) -> bool:
    if not tracked_vars:
        return False
    for sub in _iter_unpolled_expr_nodes(expr):
        if isinstance(sub, ast.Name) and sub.id in tracked_vars:
            return True
    return False


def _expr_is_ax_helper_source(expr: ast.AST, ax_vars: set[str], non_ax_vars: set[str]) -> bool:
    if isinstance(expr, ast.Call):
        _, fn_name = _call_name_parts(expr)
        return fn_name in {"ax_for", "AXHelper"}
    if isinstance(expr, ast.Name):
        return expr.id in ax_vars and expr.id not in non_ax_vars
    return False


def _collect_polling_callbacks(func_node: ast.AST) -> set[str]:
    callbacks: set[str] = set()
    for node in ast.walk(func_node):
        if isinstance(node, ast.Call) and _is_polling_call(node):
            for arg in node.args:
                if isinstance(arg, ast.Name):
                    callbacks.add(arg.id)
                elif isinstance(arg, ast.Call):
                    _, inner_fn = _call_name_parts(arg)
                    if inner_fn == "partial" and arg.args and isinstance(arg.args[0], ast.Name):
                        callbacks.add(arg.args[0].id)
            for kw in node.keywords:
                if isinstance(kw.value, ast.Name):
                    callbacks.add(kw.value.id)
    return callbacks


def _loop_has_sleep_or_wait(loop_node: ast.AST) -> bool:
    for sub in ast.walk(loop_node):
        if isinstance(sub, ast.Call):
            _, fn_name = _call_name_parts(sub)
            if fn_name:
                lower = fn_name.lower()
                if (
                    "sleep" in lower
                    or "wait" in lower
                    or any(tok in lower for tok in _POLLING_NAME_TOKENS)
                ):
                    return True
    return False


def _is_single_shot_ax_helper(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True if a same-file helper invokes ax.find/find_text_elements/get without internal polling."""
    ax_vars: set[str] = {
        arg.arg
        for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
        if _looks_like_ax_var(arg.arg)
    }
    non_ax_vars: set[str] = set()
    polling_callbacks = _collect_polling_callbacks(fn)

    def _block_has_unpolled_query(
        stmts: list[ast.stmt],
        *,
        in_polling: bool,
        cur_ax: set[str],
        cur_non_ax: set[str],
    ) -> bool:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if isinstance(stmt, ast.While):
                if _block_has_unpolled_query(
                    stmt.orelse, in_polling=in_polling, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                ):
                    return True
                continue
            if isinstance(stmt, (ast.For, ast.AsyncFor)):
                loop_poll = in_polling or _loop_has_sleep_or_wait(stmt)
                if not loop_poll and _expr_contains_single_shot_ax_query(
                    stmt.iter, cur_ax, cur_non_ax, set()
                ):
                    return True
                if _block_has_unpolled_query(
                    stmt.body, in_polling=loop_poll, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                ):
                    return True
                if _block_has_unpolled_query(
                    stmt.orelse, in_polling=in_polling, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                ):
                    return True
                continue
            if isinstance(stmt, ast.If):
                if not in_polling and _expr_contains_single_shot_ax_query(
                    stmt.test, cur_ax, cur_non_ax, set()
                ):
                    return True
                if _block_has_unpolled_query(
                    stmt.body, in_polling=in_polling, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                ):
                    return True
                if _block_has_unpolled_query(
                    stmt.orelse, in_polling=in_polling, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                ):
                    return True
                continue
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if not in_polling and _expr_contains_single_shot_ax_query(
                        item.context_expr, cur_ax, cur_non_ax, set()
                    ):
                        return True
                if _block_has_unpolled_query(
                    stmt.body, in_polling=in_polling, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                ):
                    return True
                continue
            if isinstance(stmt, ast.Try):
                for sub_body in (
                    stmt.body,
                    *(h.body for h in stmt.handlers),
                    stmt.orelse,
                    stmt.finalbody,
                ):
                    if _block_has_unpolled_query(
                        sub_body, in_polling=in_polling, cur_ax=set(cur_ax), cur_non_ax=set(cur_non_ax)
                    ):
                        return True
                continue
            if isinstance(stmt, ast.Assign):
                assigned = [name for t in stmt.targets for name in _assigned_names(t)]
                is_deferred_cb = isinstance(stmt.value, ast.Lambda) and bool(assigned) and all(
                    name in polling_callbacks for name in assigned
                )
                if (
                    not in_polling
                    and not is_deferred_cb
                    and _expr_contains_single_shot_ax_query(stmt.value, cur_ax, cur_non_ax, set())
                ):
                    return True
                is_ax_src = _expr_is_ax_helper_source(stmt.value, cur_ax, cur_non_ax)
                for name in assigned:
                    if is_ax_src:
                        cur_ax.add(name)
                        cur_non_ax.discard(name)
                    else:
                        cur_ax.discard(name)
                        cur_non_ax.add(name)
                continue
            if isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    assigned = _assigned_names(stmt.target)
                    is_deferred_cb = isinstance(stmt.value, ast.Lambda) and bool(assigned) and all(
                        name in polling_callbacks for name in assigned
                    )
                    if (
                        not in_polling
                        and not is_deferred_cb
                        and _expr_contains_single_shot_ax_query(stmt.value, cur_ax, cur_non_ax, set())
                    ):
                        return True
                    is_ax_src = _expr_is_ax_helper_source(stmt.value, cur_ax, cur_non_ax)
                    for name in assigned:
                        if is_ax_src:
                            cur_ax.add(name)
                            cur_non_ax.discard(name)
                        else:
                            cur_ax.discard(name)
                            cur_non_ax.add(name)
                continue
            if not in_polling and _expr_contains_single_shot_ax_query(stmt, cur_ax, cur_non_ax, set()):
                return True
        return False

    return _block_has_unpolled_query(
        fn.body, in_polling=False, cur_ax=ax_vars, cur_non_ax=non_ax_vars
    )


def _find_single_shot_ax_find_asserts(
    func_node: ast.AST,
    *,
    module_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] | None = None,
) -> list[int]:
    """Return line numbers of single-shot AX assertions outside polling wrappers.

    Detects direct `assert` and straight-line variable assertions backed by
    `ax.find(...)`, `ax.find_text_elements(...)`, `ax.get(...)`, or 1-level
    same-file helpers calling those methods without internal polling — even if
    an unrelated polling call occurred earlier in the test function.
    """
    init_ax_vars: set[str] = set()
    if isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for arg in (
            *func_node.args.posonlyargs,
            *func_node.args.args,
            *func_node.args.kwonlyargs,
        ):
            if _looks_like_ax_var(arg.arg):
                init_ax_vars.add(arg.arg)
    polling_callbacks = _collect_polling_callbacks(func_node)
    init_helpers: set[str] = {
        fname
        for fname, fnode in (module_funcs or {}).items()
        if fnode is not func_node and _is_single_shot_ax_helper(fnode)
    }
    bad_lines: list[int] = []

    def _apply_named_exprs(
        expr: ast.AST,
        *,
        in_polling: bool,
        cur_ss: set[str],
        cur_ax: set[str],
        cur_non_ax: set[str],
        cur_helpers: set[str],
    ) -> None:
        for sub in _iter_unpolled_expr_nodes(expr):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                name = sub.target.id
                is_ax_src = _expr_is_ax_helper_source(sub.value, cur_ax, cur_non_ax)
                is_tainted = not in_polling and (
                    _expr_contains_single_shot_ax_query(sub.value, cur_ax, cur_non_ax, cur_helpers)
                    or _expr_uses_single_shot_var(sub.value, cur_ss)
                )
                if is_ax_src:
                    cur_ax.add(name)
                    cur_non_ax.discard(name)
                else:
                    cur_ax.discard(name)
                    cur_non_ax.add(name)
                if is_tainted:
                    cur_ss.add(name)
                else:
                    cur_ss.discard(name)

    def _visit_block(
        stmts: list[ast.stmt],
        *,
        in_polling: bool,
        cur_ss: set[str],
        cur_ax: set[str],
        cur_non_ax: set[str],
        cur_helpers: set[str],
    ) -> tuple[set[str], set[str], set[str]]:
        helpers = set(cur_helpers)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested_poll = in_polling or (stmt.name in polling_callbacks)
                nested_ax = set(cur_ax)
                nested_non_ax = set(cur_non_ax)
                nested_params: set[str] = set()
                for arg in (
                    *stmt.args.posonlyargs,
                    *stmt.args.args,
                    *stmt.args.kwonlyargs,
                ):
                    nested_params.add(arg.arg)
                    if _looks_like_ax_var(arg.arg):
                        nested_ax.add(arg.arg)
                        nested_non_ax.discard(arg.arg)
                    else:
                        nested_ax.discard(arg.arg)
                _visit_block(
                    stmt.body,
                    in_polling=nested_poll,
                    cur_ss=set() if nested_poll else (cur_ss - nested_params),
                    cur_ax=nested_ax,
                    cur_non_ax=nested_non_ax,
                    cur_helpers=helpers,
                )
                if stmt.name not in polling_callbacks and _is_single_shot_ax_helper(stmt):
                    helpers.add(stmt.name)
                continue

            if isinstance(stmt, ast.While):
                _apply_named_exprs(
                    stmt.test,
                    in_polling=True,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                cur_ss, cur_ax, cur_non_ax = _visit_block(
                    stmt.body,
                    in_polling=True,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                cur_ss, cur_ax, cur_non_ax = _visit_block(
                    stmt.orelse,
                    in_polling=in_polling,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                continue

            if isinstance(stmt, (ast.For, ast.AsyncFor)):
                loop_poll = in_polling or _loop_has_sleep_or_wait(stmt)
                iter_tainted = not loop_poll and (
                    _expr_contains_single_shot_ax_query(stmt.iter, cur_ax, cur_non_ax, helpers)
                    or _expr_uses_single_shot_var(stmt.iter, cur_ss)
                )
                for name in _assigned_names(stmt.target):
                    if iter_tainted:
                        cur_ss.add(name)
                    else:
                        cur_ss.discard(name)
                    if not _looks_like_ax_var(name):
                        cur_ax.discard(name)
                cur_ss, cur_ax, cur_non_ax = _visit_block(
                    stmt.body,
                    in_polling=loop_poll,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                cur_ss, cur_ax, cur_non_ax = _visit_block(
                    stmt.orelse,
                    in_polling=in_polling,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                continue

            if isinstance(stmt, ast.If):
                _apply_named_exprs(
                    stmt.test,
                    in_polling=in_polling,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                body_ss, body_ax, body_non_ax = _visit_block(
                    stmt.body,
                    in_polling=in_polling,
                    cur_ss=set(cur_ss),
                    cur_ax=set(cur_ax),
                    cur_non_ax=set(cur_non_ax),
                    cur_helpers=helpers,
                )
                else_ss, else_ax, else_non_ax = _visit_block(
                    stmt.orelse,
                    in_polling=in_polling,
                    cur_ss=set(cur_ss),
                    cur_ax=set(cur_ax),
                    cur_non_ax=set(cur_non_ax),
                    cur_helpers=helpers,
                )
                cur_ss = body_ss | else_ss
                cur_ax = body_ax | else_ax
                cur_non_ax = body_non_ax & else_non_ax
                continue

            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        is_ax_src = _expr_is_ax_helper_source(item.context_expr, cur_ax, cur_non_ax)
                        is_tainted = not in_polling and (
                            _expr_contains_single_shot_ax_query(
                                item.context_expr, cur_ax, cur_non_ax, helpers
                            )
                            or _expr_uses_single_shot_var(item.context_expr, cur_ss)
                        )
                        for name in _assigned_names(item.optional_vars):
                            if is_ax_src:
                                cur_ax.add(name)
                                cur_non_ax.discard(name)
                            else:
                                cur_ax.discard(name)
                                cur_non_ax.add(name)
                            if is_tainted:
                                cur_ss.add(name)
                            else:
                                cur_ss.discard(name)
                cur_ss, cur_ax, cur_non_ax = _visit_block(
                    stmt.body,
                    in_polling=in_polling,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                continue

            if isinstance(stmt, ast.Try):
                try_ss, try_ax, try_non_ax = _visit_block(
                    stmt.body,
                    in_polling=in_polling,
                    cur_ss=set(cur_ss),
                    cur_ax=set(cur_ax),
                    cur_non_ax=set(cur_non_ax),
                    cur_helpers=helpers,
                )
                merged_ss, merged_ax, merged_non_ax = _visit_block(
                    stmt.orelse,
                    in_polling=in_polling,
                    cur_ss=set(try_ss),
                    cur_ax=set(try_ax),
                    cur_non_ax=set(try_non_ax),
                    cur_helpers=helpers,
                )
                for handler in stmt.handlers:
                    h_ss, h_ax, h_non_ax = _visit_block(
                        handler.body,
                        in_polling=in_polling,
                        cur_ss=cur_ss | try_ss,
                        cur_ax=cur_ax | try_ax,
                        cur_non_ax=cur_non_ax & try_non_ax,
                        cur_helpers=helpers,
                    )
                    merged_ss |= h_ss
                    merged_ax |= h_ax
                    merged_non_ax &= h_non_ax
                cur_ss, cur_ax, cur_non_ax = _visit_block(
                    stmt.finalbody,
                    in_polling=in_polling,
                    cur_ss=merged_ss,
                    cur_ax=merged_ax,
                    cur_non_ax=merged_non_ax,
                    cur_helpers=helpers,
                )
                continue

            if isinstance(stmt, ast.Assert):
                if not in_polling:
                    if _expr_contains_single_shot_ax_query(stmt.test, cur_ax, cur_non_ax, helpers):
                        bad_lines.append(getattr(stmt, "lineno", 0))
                    elif _expr_uses_single_shot_var(stmt.test, cur_ss):
                        bad_lines.append(getattr(stmt, "lineno", 0))
                _apply_named_exprs(
                    stmt.test,
                    in_polling=in_polling,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )
                continue

            if isinstance(stmt, ast.Assign):
                assigned = [name for t in stmt.targets for name in _assigned_names(t)]
                is_deferred_cb = isinstance(stmt.value, ast.Lambda) and bool(assigned) and all(
                    name in polling_callbacks for name in assigned
                )
                is_ax_src = _expr_is_ax_helper_source(stmt.value, cur_ax, cur_non_ax)
                is_tainted = (
                    not in_polling
                    and not is_deferred_cb
                    and (
                        _expr_contains_single_shot_ax_query(stmt.value, cur_ax, cur_non_ax, helpers)
                        or _expr_uses_single_shot_var(stmt.value, cur_ss)
                    )
                )
                for target in stmt.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Name)
                        and is_tainted
                    ):
                        cur_ss.add(target.value.id)
                for name in assigned:
                    if is_ax_src:
                        cur_ax.add(name)
                        cur_non_ax.discard(name)
                    else:
                        cur_ax.discard(name)
                        cur_non_ax.add(name)
                    if is_tainted:
                        cur_ss.add(name)
                    else:
                        cur_ss.discard(name)
                continue

            if isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    assigned = _assigned_names(stmt.target)
                    is_deferred_cb = isinstance(stmt.value, ast.Lambda) and bool(assigned) and all(
                        name in polling_callbacks for name in assigned
                    )
                    is_ax_src = _expr_is_ax_helper_source(stmt.value, cur_ax, cur_non_ax)
                    is_tainted = (
                        not in_polling
                        and not is_deferred_cb
                        and (
                            _expr_contains_single_shot_ax_query(
                                stmt.value, cur_ax, cur_non_ax, helpers
                            )
                            or _expr_uses_single_shot_var(stmt.value, cur_ss)
                        )
                    )
                    for name in assigned:
                        if is_ax_src:
                            cur_ax.add(name)
                            cur_non_ax.discard(name)
                        else:
                            cur_ax.discard(name)
                            cur_non_ax.add(name)
                        if is_tainted:
                            cur_ss.add(name)
                        else:
                            cur_ss.discard(name)
                continue

            if isinstance(stmt, ast.AugAssign):
                if isinstance(stmt.target, ast.Name) and not in_polling:
                    if _expr_contains_single_shot_ax_query(
                        stmt.value, cur_ax, cur_non_ax, helpers
                    ) or _expr_uses_single_shot_var(stmt.value, cur_ss):
                        cur_ss.add(stmt.target.id)
                continue

            if isinstance(stmt, ast.Expr):
                if (
                    not in_polling
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Attribute)
                    and stmt.value.func.attr in _MUTATING_CONTAINER_METHODS
                    and isinstance(stmt.value.func.value, ast.Name)
                ):
                    call_args = [*stmt.value.args, *(kw.value for kw in stmt.value.keywords)]
                    if any(
                        _expr_contains_single_shot_ax_query(arg, cur_ax, cur_non_ax, helpers)
                        or _expr_uses_single_shot_var(arg, cur_ss)
                        for arg in call_args
                    ):
                        cur_ss.add(stmt.value.func.value.id)
                _apply_named_exprs(
                    stmt.value,
                    in_polling=in_polling,
                    cur_ss=cur_ss,
                    cur_ax=cur_ax,
                    cur_non_ax=cur_non_ax,
                    cur_helpers=helpers,
                )

        return cur_ss, cur_ax, cur_non_ax

    if isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _visit_block(
            func_node.body,
            in_polling=False,
            cur_ss=set(),
            cur_ax=init_ax_vars,
            cur_non_ax=set(),
            cur_helpers=init_helpers,
        )
    return bad_lines


def _index_module_functions(path: Path) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return {}
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _collect_called_and_fixture_names(func_node: ast.AST) -> tuple[set[str], set[str]]:
    fixture_names: set[str] = set()
    if isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for arg in (
            *func_node.args.posonlyargs,
            *func_node.args.args,
            *func_node.args.kwonlyargs,
        ):
            fixture_names.add(arg.arg)
    called_names: set[str] = set()
    for node in ast.walk(func_node):
        if isinstance(node, ast.Call):
            _, fn_name = _call_name_parts(node)
            if fn_name:
                called_names.add(fn_name)
    return fixture_names, called_names


def _function_param_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    return [
        arg.arg
        for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
    ]


def _reachable_suite_functions(
    path: Path,
    target_func: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    suite_root: Path | None = None,
    include_suite_helpers: bool = False,
    enclosing_class: ast.ClassDef | None = None,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Collect target_func plus transitively referenced local helper / conftest fixture functions."""
    module_funcs = _index_module_functions(path)
    if enclosing_class is not None:
        for node in enclosing_class.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                module_funcs.setdefault(node.name, node)
    extra_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    if include_suite_helpers and suite_root is not None and suite_root.is_dir():
        for py_file in sorted(suite_root.rglob("*.py")):
            if py_file.resolve() == path.resolve():
                continue
            for fname, fnode in _index_module_functions(py_file).items():
                extra_funcs.setdefault(fname, fnode)

    seen: set[int] = {id(target_func)}
    queue: list[ast.FunctionDef | ast.AsyncFunctionDef] = [target_func]
    result: list[ast.FunctionDef | ast.AsyncFunctionDef] = [target_func]
    while queue:
        current = queue.pop(0)
        fixtures, calls = _collect_called_and_fixture_names(current)
        lookup_names = calls | (fixtures if include_suite_helpers else set())
        for name in lookup_names:
            candidate = module_funcs.get(name)
            if candidate is None and include_suite_helpers:
                candidate = extra_funcs.get(name)
            if candidate is not None and id(candidate) not in seen:
                seen.add(id(candidate))
                result.append(candidate)
                queue.append(candidate)
    return result


def _detect_capture_ui_checkpoint_calls(
    funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
) -> list[int]:
    """Detect calls to `capture_ui_checkpoint(...)` directly, via local aliases, or reachable helpers."""
    funcs_by_name = {fn.name: fn for fn in funcs}
    alias_map: dict[int, set[str]] = {id(fn): {"capture_ui_checkpoint"} for fn in funcs}

    changed = True
    while changed:
        changed = False
        for fn in funcs:
            aliases = alias_map[id(fn)]
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign):
                    src = node.value
                    is_cp = False
                    if isinstance(src, ast.Name) and src.id in aliases:
                        is_cp = True
                    elif isinstance(src, ast.Attribute) and src.attr == "capture_ui_checkpoint":
                        is_cp = True
                    elif isinstance(src, ast.Call):
                        _, c_attr = _call_name_parts(src)
                        if c_attr == "partial" and src.args:
                            first = src.args[0]
                            if (isinstance(first, ast.Name) and first.id in aliases) or (
                                isinstance(first, ast.Attribute)
                                and first.attr == "capture_ui_checkpoint"
                            ):
                                is_cp = True
                    if is_cp:
                        for target in node.targets:
                            for name in _assigned_names(target):
                                if name not in aliases:
                                    aliases.add(name)
                                    changed = True
                elif isinstance(node, ast.Call):
                    owner, attr = _call_name_parts(node)
                    callee = funcs_by_name.get(attr) if attr else None
                    if callee is None:
                        continue
                    callee_params = _function_param_names(callee)
                    pos_params = (
                        callee_params[1:]
                        if owner in {"self", "cls"}
                        and callee_params
                        and callee_params[0] in {"self", "cls"}
                        else callee_params
                    )
                    callee_aliases = alias_map[id(callee)]
                    for idx, arg in enumerate(node.args):
                        if (isinstance(arg, ast.Name) and arg.id in aliases) or (
                            isinstance(arg, ast.Attribute) and arg.attr == "capture_ui_checkpoint"
                        ):
                            if idx < len(pos_params) and pos_params[idx] not in callee_aliases:
                                callee_aliases.add(pos_params[idx])
                                changed = True
                    for kw in node.keywords:
                        if kw.arg and (
                            (isinstance(kw.value, ast.Name) and kw.value.id in aliases)
                            or (
                                isinstance(kw.value, ast.Attribute)
                                and kw.value.attr == "capture_ui_checkpoint"
                            )
                        ):
                            if kw.arg in callee_params and kw.arg not in callee_aliases:
                                callee_aliases.add(kw.arg)
                                changed = True

    call_lines: list[int] = []
    for fn in funcs:
        aliases = alias_map[id(fn)]
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            _, attr = _call_name_parts(node)
            if attr == "capture_ui_checkpoint":
                call_lines.append(getattr(node, "lineno", 0))
            elif isinstance(node.func, ast.Name) and node.func.id in aliases:
                call_lines.append(getattr(node, "lineno", 0))
    return call_lines


def _detect_execution_signals(
    funcs: list[ast.FunctionDef | ast.AsyncFunctionDef],
    target_func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict:
    has_app_launch = False
    has_ui_checkpoint = False
    has_cli_headless = False

    cp_call_lines = _detect_capture_ui_checkpoint_calls(funcs)
    has_ui_checkpoint_call = bool(cp_call_lines)
    if has_ui_checkpoint_call:
        has_ui_checkpoint = True

    target_fixtures, _ = _collect_called_and_fixture_names(target_func)
    if target_fixtures & _APP_LAUNCH_FIXTURE_NAMES:
        has_app_launch = True
    if "capture_ui_checkpoint" in target_fixtures:
        has_ui_checkpoint = True
    if any(_CLI_NAME_PATTERN.search(name) for name in target_fixtures):
        has_cli_headless = True

    for fn in funcs:
        f_fixtures, _ = _collect_called_and_fixture_names(fn)
        if f_fixtures & _APP_LAUNCH_FIXTURE_NAMES:
            has_app_launch = True
        if "capture_ui_checkpoint" in f_fixtures:
            has_ui_checkpoint = True
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            owner, attr = _call_name_parts(node)
            if attr in _GUI_CALL_NAMES:
                if attr == "capture_ui_checkpoint":
                    has_ui_checkpoint = True
                else:
                    has_app_launch = True
            elif attr in _GUI_ATTR_CALLS and owner and _looks_like_ax_var(owner):
                has_app_launch = True
            elif owner == "subprocess" and attr in _CLI_SUBPROCESS_ATTRS:
                # Check if invoking `open -a` or native `ax`/`input` helper vs CLI data command
                arg_text = " ".join(
                    c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)
                )
                if "/usr/bin/open" in arg_text or "ax.swift" in arg_text or "input.swift" in arg_text:
                    has_app_launch = True
                else:
                    has_cli_headless = True
            elif owner == "os" and attr in {"system", "popen"}:
                has_cli_headless = True
            elif owner in {"sqlite3", "requests", "httpx"}:
                has_cli_headless = True
            elif owner in {"urllib", "request"} and attr == "urlopen":
                has_cli_headless = True
            elif attr and _CLI_NAME_PATTERN.search(attr):
                has_cli_headless = True

    is_gui = has_app_launch or has_ui_checkpoint
    mode = "gui" if is_gui else ("cli_headless" if has_cli_headless else "other")
    return {
        "mode": mode,
        "has_app_launch": has_app_launch,
        "has_ui_checkpoint": has_ui_checkpoint,
        "has_ui_checkpoint_call": has_ui_checkpoint_call,
        "has_cli_headless": has_cli_headless,
    }


def _collect_unpolled_called_names(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Collect function names called outside polling loops/wrappers/callbacks."""
    polling_callbacks = _collect_polling_callbacks(func_node)
    called: set[str] = set()

    def _scan_expr(expr: ast.AST) -> None:
        for sub in _iter_unpolled_expr_nodes(expr):
            if isinstance(sub, ast.Call):
                owner, attr = _call_name_parts(sub)
                if owner is None and attr:
                    called.add(attr)

    def _scan_block(stmts: list[ast.stmt], *, in_polling: bool) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested_poll = in_polling or (stmt.name in polling_callbacks)
                _scan_block(stmt.body, in_polling=nested_poll)
                continue
            if isinstance(stmt, ast.While):
                _scan_block(stmt.body, in_polling=True)
                _scan_block(stmt.orelse, in_polling=in_polling)
                continue
            if isinstance(stmt, (ast.For, ast.AsyncFor)):
                loop_poll = in_polling or _loop_has_sleep_or_wait(stmt)
                if not loop_poll:
                    _scan_expr(stmt.iter)
                _scan_block(stmt.body, in_polling=loop_poll)
                _scan_block(stmt.orelse, in_polling=in_polling)
                continue
            if isinstance(stmt, ast.If):
                if not in_polling:
                    _scan_expr(stmt.test)
                _scan_block(stmt.body, in_polling=in_polling)
                _scan_block(stmt.orelse, in_polling=in_polling)
                continue
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                if not in_polling:
                    for item in stmt.items:
                        _scan_expr(item.context_expr)
                _scan_block(stmt.body, in_polling=in_polling)
                continue
            if isinstance(stmt, ast.Try):
                for sub_body in (
                    stmt.body,
                    *(h.body for h in stmt.handlers),
                    stmt.orelse,
                    stmt.finalbody,
                ):
                    _scan_block(sub_body, in_polling=in_polling)
                continue
            if not in_polling:
                _scan_expr(stmt)

    _scan_block(func_node.body, in_polling=False)
    return called


def _reachable_unpolled_same_file_functions(
    module_funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    target_func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    seen: set[int] = {id(target_func)}
    queue: list[ast.FunctionDef | ast.AsyncFunctionDef] = [target_func]
    result: list[ast.FunctionDef | ast.AsyncFunctionDef] = [target_func]
    while queue:
        current = queue.pop(0)
        for name in _collect_unpolled_called_names(current):
            candidate = module_funcs.get(name)
            if candidate is not None and id(candidate) not in seen:
                seen.add(id(candidate))
                result.append(candidate)
                queue.append(candidate)
    return result


def analyze_test_node(
    base,
    test,
    *,
    suite_root: Path | None = None,
    check_hygiene: bool = True,
    metric: str | None = None,
    forbid_business_ui_checkpoint: bool = False,
) -> dict:
    """Validate pytest node existence, non-parametrized contract, static hygiene, and execution mode."""
    file, *nodes = test.split("::")
    require(bool(nodes), f"pytest 节点无效：{test}")
    path = relative_file(base, file)
    require(path.is_file(), f"测试文件不存在：{file}")
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    body = tree.body
    match = None
    enclosing_class = None
    for name in nodes:
        match = next(
            (
                n
                for n in body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name
            ),
            None,
        )
        require(match is not None, f"pytest 节点不存在：{test}")
        require(not _has_parametrize_decorator(match), f"pytest 节点禁止使用 parametrize：{test}")
        if isinstance(match, ast.ClassDef):
            enclosing_class = match
        body = match.body
    require(isinstance(match, (ast.FunctionDef, ast.AsyncFunctionDef)), f"test 必须定位到函数：{test}")

    inferred_suite_root = suite_root
    if inferred_suite_root is None:
        base_path = Path(base).expanduser().resolve()
        parts = Path(file).parts
        if len(parts) >= 2 and parts[0] == "suites":
            inferred_suite_root = base_path / parts[0] / parts[1]
        else:
            inferred_suite_root = path.parent

    all_reachable = _reachable_suite_functions(
        path,
        match,
        suite_root=inferred_suite_root,
        include_suite_helpers=True,
        enclosing_class=enclosing_class,
    )
    signals = _detect_execution_signals(all_reachable, match)

    if metric is not None:
        if metric == UI_SUITE_METRIC:
            require(
                signals["has_ui_checkpoint_call"],
                f"UI 套件用例（{test}）必须调用 capture_ui_checkpoint(...)"
                "（可直接调用或经由同文件/套件内辅助函数调用）以采集 S1/U1/U2 基线与候选证据",
            )
        elif metric in BUSINESS_METRIC_NAMES and forbid_business_ui_checkpoint:
            require(
                not signals["has_ui_checkpoint_call"],
                f"业务指标 {metric} 用例（{test}）禁止调用 capture_ui_checkpoint(...)；"
                "请将 UI 结构/响应/视觉检查点迁移至独立 UI 套件（--metric UI，写入 metrics/UI.json 与 suites/UI/）",
            )

    if check_hygiene:
        module_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        if enclosing_class is not None:
            for node in enclosing_class.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    module_funcs.setdefault(node.name, node)
        for fn in all_reachable:
            bad_state_lines = _find_hardcoded_state_changed_true(fn)
            if bad_state_lines:
                require(
                    False,
                    f"pytest 节点 {test}（第 {bad_state_lines[0]} 行）禁止向 capture_ui_checkpoint 硬编码 "
                    "state_changed=True（会绕过 U1 前后状态变化校验）；请传入 before_ax 与 ax_snapshot "
                    "或基于真实状态比对结果计算布尔值",
                )
        for fn in _reachable_unpolled_same_file_functions(module_funcs, match):
            bad_find_lines = _find_single_shot_ax_find_asserts(fn, module_funcs=module_funcs)
            if bad_find_lines:
                require(
                    False,
                    f"pytest 节点 {test}（第 {bad_find_lines[0]} 行）存在无轮询的单次 AX 断言"
                    "（ax.find/find_text_elements/get 或同类单次查询 helper，易受写入后 AX 刷新竞态导致假阴性）；"
                    "请改用 ax.wait_for(...)、testkit.wait_until(...) 或显式轮询等待（eventually/while）",
                )

    return signals


def validate_test_node(
    base,
    test,
    *,
    metric: str | None = None,
    forbid_business_ui_checkpoint: bool = False,
):
    return analyze_test_node(
        base,
        test,
        check_hygiene=True,
        metric=metric,
        forbid_business_ui_checkpoint=forbid_business_ui_checkpoint,
    )


def summarize_execution_coverage(
    catalogs: dict,
    *,
    base_for_metric,
) -> dict[str, dict]:
    """Compute per-metric GUI vs CLI/headless test coverage across catalogs."""
    coverage: dict[str, dict] = {}
    for metric in ALL_CATALOG_METRICS:
        catalog = catalogs.get(metric)
        if not isinstance(catalog, dict):
            continue
        cases = catalog.get("cases", [])
        base = base_for_metric(metric)
        gui_n = 0
        cli_n = 0
        other_n = 0
        app_launch_n = 0
        cli_case_ids: list[str] = []
        non_gui_case_ids: list[str] = []
        non_app_launch_case_ids: list[str] = []
        for case in cases:
            info = analyze_test_node(base, case["test"], check_hygiene=False)
            mode = info["mode"]
            if info["has_app_launch"]:
                app_launch_n += 1
            else:
                non_app_launch_case_ids.append(case["id"])
            if mode == "gui":
                gui_n += 1
            elif mode == "cli_headless":
                cli_n += 1
                cli_case_ids.append(case["id"])
                non_gui_case_ids.append(case["id"])
            else:
                other_n += 1
                non_gui_case_ids.append(case["id"])
        total = len(cases)
        coverage[metric] = {
            "gui": gui_n,
            "cli_headless": cli_n,
            "other": other_n,
            "app_launch": app_launch_n,
            "total": total,
            "gui_ratio": round(gui_n / total, 4) if total else 0.0,
            "cli_ratio": round(cli_n / total, 4) if total else 0.0,
            "warnings": [],
            "_cli_case_ids": cli_case_ids,
            "_non_gui_case_ids": non_gui_case_ids,
            "_non_app_launch_case_ids": non_app_launch_case_ids,
        }
    return coverage


def _public_coverage_view(coverage: dict[str, dict]) -> dict[str, dict]:
    return {
        m: {k: v for k, v in stats.items() if not k.startswith("_")}
        for m, stats in coverage.items()
    }


def _is_gui_app_coverage(coverage: dict[str, dict]) -> bool:
    f1_stats = coverage.get("F1")
    f2_stats = coverage.get("F2")
    return bool(
        (f1_stats is not None and (f1_stats["app_launch"] > 0 or f1_stats["gui"] > 0))
        or (f2_stats is not None and f2_stats["gui"] > 0)
    )


def validate_suite_execution_coverage(
    catalogs: dict,
    *,
    base_for_metric,
    gui_coverage_reason: str | None = None,
) -> dict[str, dict]:
    """Enforce F2/F1/D1/UI GUI coverage gates and surface D3 GUI/CLI ratio warnings."""
    if gui_coverage_reason is not None and _clean_reason(gui_coverage_reason) is not None:
        _validate_meaningful_rationale(gui_coverage_reason, "gui_coverage_reason")
    coverage = summarize_execution_coverage(catalogs, base_for_metric=base_for_metric)

    f1_stats = coverage.get("F1")
    f2_stats = coverage.get("F2")
    d1_stats = coverage.get("D1")
    d3_stats = coverage.get("D3")
    ui_stats = coverage.get(UI_SUITE_METRIC)
    app_has_gui = _is_gui_app_coverage(coverage)
    app_has_launch = bool(
        (f1_stats is not None and f1_stats["app_launch"] > 0)
        or (f2_stats is not None and f2_stats["app_launch"] > 0)
    )

    if f2_stats is not None:
        cli_ids = f2_stats["_cli_case_ids"]
        require(
            not cli_ids,
            f"F2 连续工作流用例 {', '.join(cli_ids[:5])} 仅调用 CLI/无头接口而未启动或操作 GUI 应用；"
            "F2 必须在真实 GUI 实例中连续执行多步工作流",
        )
        if f1_stats is not None and f1_stats["app_launch"] > 0:
            non_gui_ids = f2_stats["_non_gui_case_ids"]
            require(
                not non_gui_ids,
                f"F2 连续工作流用例 {', '.join(non_gui_ids[:5])} 未启动或操作 GUI 应用"
                "（当前 F1 套件已实测 GUI 启动，F2 必须在真实 GUI 实例中连续执行）",
            )

    if ui_stats is not None and f1_stats is not None and f1_stats["app_launch"] > 0:
        non_launch_ids = ui_stats["_non_app_launch_case_ids"]
        require(
            not non_launch_ids,
            f"UI 套件用例 {', '.join(non_launch_ids[:5])} 未启动或操作 GUI 应用"
            "（当前 F1 套件已实测 GUI 启动，UI 套件用例必须在真实 GUI 实例中交互并采集检查点）",
        )

    if f1_stats is not None:
        cli_n = f1_stats["cli_headless"]
        gui_n = f1_stats["gui"]
        total_n = f1_stats["total"]
        if cli_n > 0 and (gui_n == 0 or (total_n > 0 and cli_n / total_n > 0.5)):
            require(
                _clean_reason(gui_coverage_reason) is not None,
                f"F1 用例以 CLI/无头为主（GUI={gui_n}/{total_n}，CLI/无头={cli_n}/{total_n}）；"
                "F1 须覆盖真实 GUI 交互，若目标应用确为无头/CLI 主导须提供非空具体的 gui_coverage_reason 说明",
            )
            _validate_meaningful_rationale(gui_coverage_reason, "F1 的 gui_coverage_reason")

    if d1_stats is not None and d1_stats["total"] > 0:
        d1_cli = d1_stats["cli_headless"]
        d1_gui = d1_stats["gui"]
        d1_total = d1_stats["total"]
        if (app_has_gui and d1_cli > 0) or app_has_launch:
            required_d1_gui = max(1, (d1_total + 3) // 4)
            if d1_gui < required_d1_gui:
                if d1_gui == 0 and d1_cli > 0:
                    d1_msg = (
                        f"D1 持久化用例为纯无头/CLI 执行（GUI=0/{d1_total}，CLI/无头={d1_cli}/{d1_total}），"
                        "但目标应用已包含 GUI 测试；"
                        f"D1 至少须包含 {required_d1_gui} 条真实 GUI 写入并重启恢复用例"
                        "（总用例 >= 4 时至少 25% 为 GUI），"
                        "若应用确无 GUI 写入路径须提供非空具体的 gui_coverage_reason 说明"
                    )
                else:
                    d1_msg = (
                        f"D1 持久化用例的 GUI 覆盖不足（GUI={d1_gui}/{d1_total}，CLI/无头={d1_cli}/{d1_total}）；"
                        f"总用例为 {d1_total} 时至少须包含 {required_d1_gui} 条真实 GUI 写入并重启恢复用例"
                        "（>= 1 且总用例 >= 4 时至少 25%），"
                        "若应用确无对应 GUI 写入路径须提供非空具体的 gui_coverage_reason 说明"
                    )
                require(_clean_reason(gui_coverage_reason) is not None, d1_msg)
                _validate_meaningful_rationale(gui_coverage_reason, "D1 的 gui_coverage_reason")
                d1_stats["warnings"].append(
                    f"D1 GUI 覆盖低于门槛（GUI={d1_gui}/{d1_total}，要求 >= {required_d1_gui}），"
                    "已由 gui_coverage_reason 显式豁免"
                )

    if d3_stats is not None and app_has_gui and d3_stats["total"] > 0:
        d3_cli = d3_stats["cli_headless"]
        d3_gui = d3_stats["gui"]
        d3_total = d3_stats["total"]
        if d3_cli > 0 and d3_gui == 0:
            d3_stats["warnings"].append(
                f"D3 完整性用例当前为 100% 纯 CLI/无头（GUI=0/{d3_total}，CLI/无头={d3_cli}/{d3_total}，"
                f"gui_ratio=0.0，cli_ratio={d3_stats['cli_ratio']}）；"
                "建议补充真实 GUI 取消弹窗/中途关闭失败回滚原子性与跨实体级联删除用例"
            )
        elif d3_cli > 0 and d3_stats["gui_ratio"] < 0.25:
            d3_stats["warnings"].append(
                f"D3 完整性用例 GUI 占比较低（GUI={d3_gui}/{d3_total}，CLI/无头={d3_cli}/{d3_total}，"
                f"gui_ratio={d3_stats['gui_ratio']}，cli_ratio={d3_stats['cli_ratio']}）；"
                "建议核查是否已覆盖真实 GUI 取消/失败回滚原子性与级联完整性"
            )

    return _public_coverage_view(coverage)


def f1_dependencies_sha256(catalogs):
    f2_cases = catalogs.get("F2", {}).get("cases", []) if isinstance(catalogs, dict) else []
    referenced_f1_ids = {
        step["f1_id"]
        for case in f2_cases
        for step in case.get("steps", [])
        if isinstance(step, dict) and step.get("f1_id")
    }
    f1_by_id = {
        case["id"]: case
        for case in (catalogs.get("F1", {}).get("cases", []) if isinstance(catalogs, dict) else [])
        if isinstance(case, dict) and "id" in case
    }
    return digest({fid: f1_by_id.get(fid) for fid in sorted(referenced_f1_ids)})


def package_files(path):
    return inventory(
        path,
        exclude={"manifest.json"},
        exclude_names=_PACKAGE_EXCLUDE_NAMES,
        exclude_prefixes=("history/",),
    )


def _validate_normalization_config(norm_in: dict) -> dict:
    return validate_normalization_config(norm_in)


def _metric_frozen_versions(meta: dict | None) -> list[str]:
    if not isinstance(meta, dict):
        return []
    versions = {
        v.strip()
        for v in (meta.get("frozen_versions") or ())
        if isinstance(v, str) and v.strip()
    }
    if meta.get("status") == "frozen":
        ver = meta.get("version")
        if isinstance(ver, str) and ver.strip():
            versions.add(ver.strip())
    return sorted(versions)


def _has_frozen_metrics(manifest: dict | None, *, metrics_subset=None) -> bool:
    if not isinstance(manifest, dict):
        return False
    metrics = manifest.get("metrics")
    if not isinstance(metrics, dict):
        return False
    allowed = set(metrics_subset) if metrics_subset is not None else None
    return any(
        (allowed is None or name in allowed)
        and isinstance(meta, dict)
        and meta.get("status") == "frozen"
        for name, meta in metrics.items()
    )


def _has_ever_frozen_metrics(manifest: dict | None, *, metrics_subset=None) -> bool:
    if not isinstance(manifest, dict):
        return False
    metrics = manifest.get("metrics")
    if not isinstance(metrics, dict):
        return False
    allowed = set(metrics_subset) if metrics_subset is not None else None
    return any(
        (allowed is None or name in allowed)
        and isinstance(meta, dict)
        and (meta.get("status") == "frozen" or bool(_metric_frozen_versions(meta)))
        for name, meta in metrics.items()
    )


def _has_ever_frozen_business_metrics(manifest: dict | None) -> bool:
    return _has_ever_frozen_metrics(manifest, metrics_subset=BUSINESS_METRIC_NAMES)


def _has_ever_frozen_ui_metric(manifest: dict | None) -> bool:
    return _has_ever_frozen_metrics(manifest, metrics_subset=(UI_SUITE_METRIC,))


def _numeric_version_parts(version: str):
    match = re.fullmatch(r"([A-Za-z_-]*)(\d+(?:\.\d+)*)", version.strip())
    if not match:
        return None
    return (match.group(1).casefold(), tuple(int(x) for x in match.group(2).split(".")))


def _select_manifest_version(
    current_version: str | None,
    metric_versions: list[str],
    *,
    bumped_version: str | None = None,
) -> str:
    versions = [v.strip() for v in metric_versions if isinstance(v, str) and v.strip()]
    if not versions:
        return current_version or DEFAULT_VERSION
    if len(set(versions)) == 1:
        return versions[0]
    parsed = [(v, _numeric_version_parts(v)) for v in versions]
    if all(p is not None for _, p in parsed):
        prefixes = {p[0] for _, p in parsed if p is not None}
        if len(prefixes) == 1:
            return max(parsed, key=lambda item: item[1][1])[0]
    if bumped_version and bumped_version in versions:
        return bumped_version
    if current_version in versions:
        return current_version
    return versions[-1]


def _validate_s1_selector_v2(selector, cid: str) -> None:
    require(isinstance(selector, dict), f"UI 检查点 {cid} s1 selector 须为对象")
    require(
        "identifier" not in selector,
        f"UI 检查点 {cid} v2 S1 selector 禁止包含私有 identifier 字段",
    )
    sel_attrs = selector.get("attributes")
    if isinstance(sel_attrs, dict):
        require(
            "identifier" not in sel_attrs,
            f"UI 检查点 {cid} v2 S1 selector.attributes 禁止包含私有 identifier 字段",
        )
    if "role_group" in selector:
        rg = selector["role_group"]
        require(
            isinstance(rg, str) and rg in ROLE_GROUPS,
            f"UI 检查点 {cid} v2 S1 selector 使用了未知 role_group：{rg!r}",
        )
    if "ancestor" in selector and selector["ancestor"] is not None:
        _validate_s1_selector_v2(selector["ancestor"], cid)


def _validate_ui_checks_v2_strict(
    ui_doc: dict,
    *,
    gold_dir: Path | str | None = None,
    valid_case_ids=None,
) -> dict:
    stats = validate_ui_checks_v2(ui_doc, gold_dir=gold_dir, valid_case_ids=valid_case_ids)
    for check in ui_doc.get("checks", []):
        if not isinstance(check, dict):
            continue
        cid = str(check.get("id") or "")
        source = check.get("source")
        if source is not None:
            require(
                source in {"manual", "auto_capture"},
                f"UI 检查点 {cid} source 无效：{source!r}",
            )
        s1 = check.get("s1")
        if isinstance(s1, dict) and s1.get("status") == "applicable":
            assertions = s1.get("assertions")
            require(
                isinstance(assertions, list) and len(assertions) > 0,
                f"UI 检查点 {cid} s1 为 applicable 时 assertions 不能为空",
            )
            for assertion in assertions:
                _validate_s1_selector_v2(assertion.get("selector"), cid)
                a_attrs = assertion.get("attributes")
                if isinstance(a_attrs, dict):
                    require(
                        "identifier" not in a_attrs,
                        f"UI 检查点 {cid} v2 S1 assertion.attributes 禁止包含私有 identifier 字段",
                    )
    return stats


def _check_owner_metric(check_entry: dict, case_to_metric: dict[str, str]) -> str | None:
    case_id = check_entry.get("case_id")
    if case_id is not None and case_id in case_to_metric:
        return case_to_metric[case_id]
    metric = check_entry.get("metric")
    return metric if metric in ALL_CATALOG_METRICS else None


def _semantic_check_payload(check_entry: dict) -> dict:
    return {k: check_entry.get(k) for k in ("id", "case_id", "metric", "label", "s1", "u1", "u2")}


def _ui_checks_manifest_entry(path):
    ui_path = Path(path) / "ui_checks.json"
    if not ui_path.is_file():
        return {
            "path": "ui_checks.json",
            "sha256": None,
            "count": 0,
            "s1_count": 0,
            "u1_count": 0,
            "u2_count": 0,
            "u2_formula_version": U2_FORMULA_VERSION,
            "status": "not_configured",
        }
    ui_doc = read_json(ui_path)
    stats = _validate_ui_checks_v2_strict(ui_doc, gold_dir=path)
    return {
        "path": "ui_checks.json",
        "sha256": sha256(ui_path),
        "count": stats["count"],
        "s1_count": stats["s1_count"],
        "u1_count": stats["u1_count"],
        "u2_count": stats["u2_count"],
        "u2_formula_version": stats["u2_formula_version"],
        "status": "configured" if stats["count"] > 0 else "not_configured",
    }


def _data_interfaces_manifest_entry(path) -> dict:
    di_path = Path(path) / DATA_INTERFACES_FILENAME
    if not di_path.is_file():
        return {
            "path": DATA_INTERFACES_FILENAME,
            "sha256": None,
            "schema_version": None,
            "interface_version": None,
            "interface_count": 0,
            "categories": [],
            "not_applicable": False,
            "status": "not_configured",
        }
    doc = load_and_validate_data_interfaces(di_path)
    interfaces = doc.get("interfaces") or []
    return {
        "path": DATA_INTERFACES_FILENAME,
        "sha256": sha256(di_path),
        "schema_version": doc["schema_version"],
        "interface_version": doc["interface_version"],
        "interface_count": len(interfaces),
        "categories": sorted({
            i["category"] for i in interfaces if isinstance(i, dict) and isinstance(i.get("category"), str)
        }),
        "not_applicable": bool(doc.get("not_applicable", False)),
        "status": "not_applicable" if doc.get("not_applicable") else "configured",
    }


def _sync_project_data_interfaces(
    project: Path,
    directory: Path,
    *,
    existing_manifest: dict | None = None,
    allow_mutate_frozen: bool = False,
) -> Path | None:
    """Validate and copy `<project>/data-interfaces.json` into `benchmark_gold/` if present."""
    src = Path(project).expanduser().resolve() / DATA_INTERFACES_FILENAME
    if not src.is_file():
        return None
    load_and_validate_data_interfaces(src)
    dst = Path(directory).expanduser().resolve() / DATA_INTERFACES_FILENAME
    src_sha = sha256(src)
    if dst.is_file() and sha256(dst) == src_sha:
        return dst
    if not allow_mutate_frozen and _has_frozen_metrics(existing_manifest):
        require(
            False,
            "存在已冻结指标时不能修改 data-interfaces.json 契约；请先使用 reset-reference 或在独立版本中更新",
        )
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def seal(path, manifest):
    directory = Path(path).expanduser().resolve()
    manifest = copy.deepcopy(manifest)
    manifest.pop("manifest_sha256", None)
    manifest.setdefault("schema_version", SCHEMA_VERSION)
    manifest.setdefault("format", FORMAT)
    manifest.setdefault("version", DEFAULT_VERSION)
    manifest.setdefault("created_at", now())
    manifest["updated_at"] = now()
    manifest.setdefault("minimums", dict(DEFAULT_MINIMUMS))
    manifest.setdefault("minimums_reason", None)
    manifest.setdefault("minimums_per_metric_reasons", {})
    manifest.setdefault("gui_coverage_reason", None)
    manifest.setdefault("ui_coverage_reason", None)
    manifest.setdefault("role_equivalence", copy.deepcopy(ROLE_GROUPS))
    manifest.setdefault("normalization", {"dynamic_text": [], "ignore_identifiers": []})
    manifest.setdefault("brand_tokens", [])
    manifest.setdefault("reference_b", None)
    manifest.setdefault("original_a", None)
    manifest.setdefault("project_binding", None)

    metrics_map = manifest.get("metrics", {})
    required_metrics = (
        ALL_CATALOG_METRICS if UI_SUITE_METRIC in metrics_map else BUSINESS_METRIC_NAMES
    )
    states = [metrics_map[m]["status"] for m in required_metrics if m in metrics_map]
    manifest["status"] = (
        "frozen"
        if len(states) == len(required_metrics) and all(s == "frozen" for s in states)
        else "validated"
        if len(states) == len(required_metrics) and all(s in {"validated", "frozen"} for s in states)
        else "draft"
    )
    manifest["ui_checks"] = _ui_checks_manifest_entry(directory)
    manifest["data_interfaces"] = _data_interfaces_manifest_entry(directory)
    manifest["files"] = package_files(directory)
    manifest["manifest_sha256"] = digest(manifest)
    write_json(directory / "manifest.json", manifest)
    return manifest


class MetricGold:
    """Self-contained v2 per-metric Gold package anchored to verified reference_b."""

    def __init__(self, path, *, formal=False, allow_validated=False):
        self.path = Path(path).expanduser().resolve()
        self.manifest = read_json(relative_file(self.path, "manifest.json"))
        manifest = self.manifest
        require(
            isinstance(manifest, dict)
            and manifest.get("schema_version") == SCHEMA_VERSION
            and manifest.get("format") == FORMAT,
            "需要 metric-cases schema v2；旧 episode 包不再支持，请按指标重新生成",
        )
        identifier(manifest.get("gold_id"))
        require(isinstance(manifest.get("version"), str) and bool(manifest["version"].strip()), "manifest.version 无效")
        raw_per_metric = manifest.get("minimums_per_metric_reasons")
        self.minimums = validate_minimums(
            manifest.get("minimums"),
            manifest.get("minimums_reason"),
            per_metric_reasons=raw_per_metric if raw_per_metric is not None else None,
            project_binding=manifest.get("project_binding"),
        )
        self.minimums_reason = _clean_reason(manifest.get("minimums_reason"))
        self.minimums_per_metric_reasons = _clean_per_metric_reasons(raw_per_metric)
        self.gui_coverage_reason = _clean_reason(manifest.get("gui_coverage_reason"))
        self.ui_coverage_reason = _clean_reason(manifest.get("ui_coverage_reason"))
        if self.ui_coverage_reason is not None:
            _validate_meaningful_rationale(self.ui_coverage_reason, "ui_coverage_reason")
        if "role_equivalence" in manifest and manifest["role_equivalence"] is not None:
            require(manifest["role_equivalence"] in SUPPORTED_ROLE_EQUIVALENCES, "role_equivalence 与支持的版本不一致")
        if "normalization" in manifest and manifest["normalization"] is not None:
            _validate_normalization_config(manifest["normalization"])
        require(isinstance(manifest.get("metrics"), dict), "manifest.metrics 须为指标映射")
        require(
            manifest.get("manifest_sha256")
            == digest({k: v for k, v in manifest.items() if k != "manifest_sha256"}),
            "Gold manifest 摘要不匹配",
        )
        require(manifest.get("files") == package_files(self.path), "Gold 文件清单或内容摘要不匹配")

        has_ui_suite = UI_SUITE_METRIC in manifest.get("metrics", {})
        self.catalogs = {}
        for metric, meta in manifest.get("metrics", {}).items():
            require(metric in ALL_CATALOG_METRICS, f"未知指标：{metric}")
            require(
                isinstance(meta, dict) and meta.get("status") in {"draft", "validated", "frozen"},
                f"{metric} 元数据状态无效",
            )
            if "frozen_versions" in meta:
                fvers = meta["frozen_versions"]
                require(
                    isinstance(fvers, list)
                    and all(isinstance(v, str) and bool(v.strip()) for v in fvers),
                    f"{metric} frozen_versions 格式无效",
                )
                if meta.get("status") == "frozen":
                    require(
                        isinstance(meta.get("version"), str) and meta["version"].strip() in fvers,
                        f"{metric} 已冻结但当前版本未记录在 frozen_versions 中",
                    )
            catalog = read_json(relative_file(self.path, f"metrics/{metric}.json"))
            require(digest(catalog) == meta.get("definition_sha256"), f"{metric} 用例定义已变化")
            suite_dir = self.path / "suites" / metric
            require(suite_dir.is_dir(), f"{metric} 测试套件目录缺失")
            require(
                meta.get("suite_files") == inventory(suite_dir, exclude_names=_SUITE_EXCLUDE_NAMES),
                f"{metric} 测试文件已变化",
            )
            if "case_count" in meta:
                require(meta["case_count"] == len(catalog["cases"]), f"{metric} case_count 与目录不一致")
            if meta.get("status") == "frozen":
                min_required = self.minimums.get(
                    metric,
                    DEFAULT_UI_MINIMUM if metric == UI_SUITE_METRIC else DEFAULT_MINIMUMS[metric],
                )
                require(
                    len(catalog["cases"]) >= min_required,
                    f"{metric} 已冻结但用例数不足最低要求（至少需要 {min_required} 个不重复用例）",
                )
            self.catalogs[metric] = catalog
            for case in catalog["cases"]:
                validate_test_node(
                    self.path,
                    case["test"],
                    metric=metric,
                    forbid_business_ui_checkpoint=has_ui_suite,
                )

        validate_catalogs(self.catalogs, minimums=self.minimums)
        self.execution_coverage = validate_suite_execution_coverage(
            self.catalogs,
            base_for_metric=lambda _m: self.path,
            gui_coverage_reason=self.gui_coverage_reason,
        )

        all_case_ids = {c["id"] for cat in self.catalogs.values() for c in cat["cases"]}
        ui_path = self.path / "ui_checks.json"
        ui_meta = manifest.get("ui_checks")
        if ui_path.is_file():
            self.ui_checks = read_json(ui_path)
            _validate_ui_checks_v2_strict(
                self.ui_checks,
                gold_dir=self.path,
                valid_case_ids=all_case_ids if self.catalogs else None,
            )
            if isinstance(ui_meta, dict) and ui_meta.get("sha256") is not None:
                require(ui_meta["sha256"] == sha256(ui_path), "manifest.ui_checks 摘要不匹配")
            self.ui = {check["id"]: check for check in self.ui_checks.get("checks", [])}
        else:
            if isinstance(ui_meta, dict) and ui_meta.get("sha256") is not None:
                require(False, "manifest 声明的 ui_checks.json 文件缺失")
            self.ui_checks = None
            self.ui = {}

        # Backward-compatible data-interfaces.json anchoring: validate when present, allow legacy Golds without it.
        di_path = self.path / DATA_INTERFACES_FILENAME
        di_meta = manifest.get("data_interfaces")
        if di_path.is_file():
            self.data_interfaces = load_and_validate_data_interfaces(di_path)
            if isinstance(di_meta, dict) and di_meta.get("sha256") is not None:
                require(di_meta["sha256"] == sha256(di_path), "manifest.data_interfaces 摘要不匹配")
        else:
            if isinstance(di_meta, dict) and di_meta.get("sha256") is not None:
                require(False, "manifest 声明的 data-interfaces.json 文件缺失")
            self.data_interfaces = None

        self.hash = sha256(self.path / "manifest.json")
        self.metric_mode = True
        self.values = {f"metrics/{m}.json": c for m, c in self.catalogs.items()}
        if self.ui_checks is not None:
            self.values["ui_checks.json"] = self.ui_checks
        if self.data_interfaces is not None:
            self.values[DATA_INTERFACES_FILENAME] = self.data_interfaces

        if formal:
            self.require_formal(allow_validated=allow_validated)

    def catalog_metrics(self) -> list[str]:
        return [m for m in ALL_CATALOG_METRICS if m in self.catalogs]

    def ui_owned_checks(self) -> list[dict]:
        if not isinstance(self.ui_checks, dict):
            return []
        case_to_metric = {
            case["id"]: m for m, cat in self.catalogs.items() for case in cat["cases"]
        }
        return [
            chk
            for chk in (self.ui_checks.get("checks") or [])
            if isinstance(chk, dict)
            and _check_owner_metric(chk, case_to_metric) == UI_SUITE_METRIC
        ]

    def require_formal(self, metrics=None, *, allow_validated=False):
        if metrics is None:
            selected = (
                list(ALL_CATALOG_METRICS)
                if UI_SUITE_METRIC in self.catalogs
                else list(BUSINESS_METRIC_NAMES)
            )
        else:
            selected = list(dict.fromkeys(metrics))
            require(selected, "正式评测至少需要指定一个指标")
            unknown = [m for m in selected if m not in ALL_CATALOG_METRICS]
            require(not unknown, f"未知指标：{', '.join(unknown)}")
        missing = [m for m in selected if m not in self.catalogs]
        require(not missing, f"正式评测所需指标尚未生成：{', '.join(missing)}")
        allowed_states = {"validated", "frozen"} if allow_validated else {"frozen"}
        for metric in selected:
            minimum = self.minimums.get(
                metric,
                DEFAULT_UI_MINIMUM if metric == UI_SUITE_METRIC else DEFAULT_MINIMUMS[metric],
            )
            require(
                len(self.catalogs[metric]["cases"]) >= minimum,
                f"{metric} 至少需要 {minimum} 个不重复用例",
            )
            state = self.manifest["metrics"][metric]["status"]
            require(
                state in allowed_states,
                f"{metric} 尚未完成验证或冻结" if allow_validated else f"{metric} 尚未冻结",
            )
            self.validation(metric)
        if UI_SUITE_METRIC in selected:
            require(
                bool(self.ui_owned_checks()),
                "正式评测或冻结 UI 套件要求 ui_checks.json 至少配置 1 个归属 UI 指标的检查点",
            )
        if "F2" in selected:
            f1_meta = self.manifest["metrics"].get("F1")
            require(
                "F1" in self.catalogs
                and isinstance(f1_meta, dict)
                and f1_meta.get("status") in {"validated", "frozen"},
                "正式评测 F2 要求依赖的 F1 至少已完成验证或冻结（不能为 draft）",
            )
            if "F1" not in selected:
                self.validation("F1")
            validate_catalogs(self.catalogs, minimums=self.minimums, bind_f1=True)

    def validation(self, metric):
        require(metric in self.catalogs, f"尚未生成指标：{metric}")
        record = read_json(relative_file(self.path, f"validation/{metric}.json"))
        meta = self.manifest["metrics"][metric]
        require(
            record.get("definition_sha256") == meta["definition_sha256"]
            and record.get("suite_files") == meta["suite_files"],
            f"{metric} 验证结果已过期",
        )
        reference = record.get("reference")
        require(
            isinstance(reference, dict) and bool(reference.get("app_sha256")),
            f"{metric} 验证缺少 reference_b App 身份记录",
        )
        ref_b = self.manifest.get("reference_b")
        require(
            isinstance(ref_b, dict) and bool(ref_b.get("app_sha256")),
            "Gold manifest 缺少 reference_b App 身份记录",
        )
        require(
            reference.get("app_sha256") == ref_b.get("app_sha256"),
            f"{metric} 验证记录的 reference_b app_sha256 与 manifest.reference_b 不一致",
        )
        if ref_b.get("bundle_id") and reference.get("bundle_id"):
            require(
                reference.get("bundle_id") == ref_b.get("bundle_id"),
                f"{metric} 验证记录的 reference_b bundle_id 与 manifest.reference_b 不一致",
            )
        if metric == "F2":
            expected_f1_dep = f1_dependencies_sha256(self.catalogs)
            require(
                record.get("f1_dependencies_sha256") == expected_f1_dep,
                "F2 验证记录绑定的 F1 依赖摘要（f1_dependencies_sha256）已过期，请重新验证 F2",
            )
        expected = {c["id"] for c in self.catalogs[metric]["cases"]}
        results = record.get("results", [])
        require(
            len(results) == len(expected) and {r["case_id"] for r in results} == expected,
            f"{metric} 缺少独立用例运行结果或存在重复结果",
        )
        require(
            all(
                r.get("status") == "passed"
                and r.get("pytest_exit_code") == 0
                and not r.get("execution_errors")
                for r in results
            ),
            f"{metric} 仍有失败、阻塞、无效、跳过或清理错误",
        )
        for result in results:
            require("pytest.log" in result.get("artifacts", {}), f"{metric} 缺少实际运行日志")
            for artifact in result["artifacts"].values():
                require(
                    sha256(relative_file(self.path, artifact["path"])) == artifact["sha256"],
                    f"{metric} 验证日志摘要不匹配",
                )
        return record

    def summary(self):
        shortages = validate_catalogs(self.catalogs, minimums=self.minimums)
        below_floor = minimums_below_floor(self.minimums, self.minimums_per_metric_reasons)
        ui_present = UI_SUITE_METRIC in self.catalogs or UI_SUITE_METRIC in self.minimums
        summary_metrics = ALL_CATALOG_METRICS if ui_present else BUSINESS_METRIC_NAMES
        required_for_gui = _is_gui_app_coverage(self.execution_coverage)
        if ui_present:
            ui_meta = self.manifest.get("metrics", {}).get(UI_SUITE_METRIC, {})
            ui_count = len(self.catalogs.get(UI_SUITE_METRIC, {}).get("cases", []))
            ui_min = self.minimums.get(UI_SUITE_METRIC, DEFAULT_UI_MINIMUM)
            ui_suite_summary = {
                "status": ui_meta.get("status", "not_generated"),
                "configured": True,
                "case_count": ui_count,
                "count": ui_count,
                "minimum": ui_min,
                "missing": shortages[UI_SUITE_METRIC],
                "required_for_gui": required_for_gui,
                "ui_coverage_reason": self.ui_coverage_reason,
            }
        else:
            ui_suite_summary = {
                "status": "not_configured",
                "configured": False,
                "case_count": 0,
                "minimum": None,
                "required_for_gui": required_for_gui,
                "ui_coverage_reason": self.ui_coverage_reason,
            }
        return {
            "schema_version": SCHEMA_VERSION,
            "format": FORMAT,
            "gold_id": self.manifest["gold_id"],
            "version": self.manifest["version"],
            "status": self.manifest["status"],
            "manifest_sha256": self.hash,
            "path": str(self.path),
            "minimums": dict(self.minimums),
            "minimums_reason": self.minimums_reason,
            "minimums_per_metric_reasons": dict(self.minimums_per_metric_reasons),
            "minimums_below_floor": below_floor,
            "gui_coverage_reason": self.gui_coverage_reason,
            "ui_coverage_reason": self.ui_coverage_reason,
            "execution_coverage": copy.deepcopy(self.execution_coverage),
            "shortages": shortages,
            "reference_b": copy.deepcopy(self.manifest.get("reference_b")),
            "original_a": copy.deepcopy(self.manifest.get("original_a")),
            "project_binding": copy.deepcopy(self.manifest.get("project_binding")),
            "ui_suite": ui_suite_summary,
            "ui_checks": copy.deepcopy(self.manifest.get("ui_checks")),
            "data_interfaces": copy.deepcopy(self.manifest.get("data_interfaces")),
            "metrics": {
                m: {
                    "version": self.manifest.get("metrics", {}).get(m, {}).get("version"),
                    "count": len(self.catalogs.get(m, {}).get("cases", [])),
                    "minimum": self.minimums.get(
                        m,
                        DEFAULT_UI_MINIMUM if m == UI_SUITE_METRIC else DEFAULT_MINIMUMS[m],
                    ),
                    "missing": shortages[m],
                    "status": self.manifest.get("metrics", {}).get(m, {}).get("status", "not_generated"),
                    **(
                        {"execution_coverage": copy.deepcopy(self.execution_coverage[m])}
                        if m in self.execution_coverage
                        else {}
                    ),
                }
                for m in summary_metrics
            },
        }

    def candidate_relation(self, identity):
        cand_sha = identity.get("app_sha256") if isinstance(identity, dict) else None
        result = {}
        for key in ("original_a", "reference_b"):
            entry = self.manifest.get(key)
            ref_sha = entry.get("app_sha256") if isinstance(entry, dict) else None
            result[key] = bool(cand_sha and ref_sha and cand_sha == ref_sha)
        return result

    def list_targets(self):
        return {
            **self.summary(),
            "catalogs": copy.deepcopy(self.catalogs),
            "ui_checks_document": copy.deepcopy(self.ui_checks),
            "references_are_advisory": True,
            "execution": "independent pytest case nodes",
        }

    def reset_reference(
        self,
        *,
        reference_b,
        original_a=None,
        project_binding=None,
        brand_tokens=None,
        reason=None,
        archive=True,
    ) -> dict:
        result = _reset_reference_directory(
            self.path,
            reference_b=reference_b,
            original_a=original_a,
            project_binding=project_binding,
            brand_tokens=brand_tokens,
            reason=reason,
            archive=archive,
        )
        self.__init__(self.path)
        return result


def _reset_reference_directory(
    directory: Path,
    *,
    reference_b,
    original_a=None,
    project_binding=None,
    brand_tokens=None,
    reason=None,
    archive: bool = True,
) -> dict:
    directory = Path(directory).expanduser().resolve()
    require((directory / "manifest.json").is_file(), "尚未创建 Benchmark Gold，无法执行 reset-reference")
    require(
        isinstance(reference_b, dict) and bool(reference_b.get("app_sha256")),
        "reset-reference 须提供带 app_sha256 的新 reference_b 身份",
    )
    if original_a is not None:
        require(isinstance(original_a, dict), "original_a 须为对象")
    if project_binding is not None:
        require(isinstance(project_binding, dict), "project_binding 须为对象")

    existing = MetricGold(directory)
    previous_ref = copy.deepcopy(existing.manifest.get("reference_b"))
    previous_status = existing.manifest.get("status")
    downgraded = sorted(
        m for m, meta in (existing.manifest.get("metrics") or {}).items()
        if isinstance(meta, dict) and meta.get("status") != "draft"
    )

    manifest = copy.deepcopy(existing.manifest)
    for meta in (manifest.get("metrics") or {}).values():
        if isinstance(meta, dict):
            meta["status"] = "draft"
    manifest["reference_b"] = copy.deepcopy(reference_b)
    if original_a is not None:
        manifest["original_a"] = copy.deepcopy(original_a)
    manifest["project_binding"] = copy.deepcopy(project_binding) if project_binding is not None else None
    manifest["brand_tokens"] = _merge_brand_tokens(brand_tokens, reference_b)
    manifest["last_reference_reset"] = {
        "reset_at": now(),
        "reason": _clean_reason(reason),
        "previous_reference_b_sha256": (
            previous_ref.get("app_sha256") if isinstance(previous_ref, dict) else None
        ),
        "previous_status": previous_status,
        "downgraded_metrics": downgraded,
    }

    project_dir = directory.parent
    archive_dir: Path | None = None
    if archive:
        archive_dir = project_dir / "replica/gold-history/reference-reset" / uuid.uuid4().hex
        archive_dir.mkdir(parents=True, exist_ok=True)
        for item_name in ("manifest.json", "ui_checks.json", DATA_INTERFACES_FILENAME):
            src_file = directory / item_name
            if src_file.is_file():
                shutil.copy2(src_file, archive_dir / item_name)
        for dir_name in ("metrics", "validation", "evidence"):
            src_dir = directory / dir_name
            if src_dir.is_dir():
                shutil.copytree(src_dir, archive_dir / dir_name)

    backup_dir = project_dir / "replica/work/gold-reset-backup" / uuid.uuid4().hex
    backup_dir.mkdir(parents=True, exist_ok=True)
    moved: list[tuple[Path, Path]] = []
    manifest_backup = backup_dir / "manifest.json"
    shutil.copy2(directory / "manifest.json", manifest_backup)
    try:
        for rel in ("validation", "evidence", "ui_checks.json", DATA_INTERFACES_FILENAME):
            target = directory / rel
            if target.exists():
                backup_target = backup_dir / rel
                shutil.move(str(target), str(backup_target))
                moved.append((target, backup_target))
        _sync_project_data_interfaces(
            project_dir,
            directory,
            existing_manifest=manifest,
            allow_mutate_frozen=True,
        )
        seal(directory, manifest)
        refreshed = MetricGold(directory)
    except Exception:
        di_created = directory / DATA_INTERFACES_FILENAME
        if di_created.exists():
            di_created.unlink()
        for orig_path, backup_path in reversed(moved):
            if orig_path.exists():
                if orig_path.is_dir():
                    shutil.rmtree(orig_path)
                else:
                    orig_path.unlink()
            if backup_path.exists():
                shutil.move(str(backup_path), str(orig_path))
        if manifest_backup.is_file():
            shutil.copy2(manifest_backup, directory / "manifest.json")
        raise
    finally:
        shutil.rmtree(backup_dir, ignore_errors=True)

    return {
        **refreshed.summary(),
        "reset": True,
        "downgraded_metrics": downgraded,
        "previous_reference_b": previous_ref,
        "archive_path": str(archive_dir) if archive_dir is not None else None,
        "reason": _clean_reason(reason),
    }


def reset_reference(
    project,
    *,
    reference_b,
    original_a=None,
    project_binding=None,
    brand_tokens=None,
    reason=None,
    archive: bool = True,
) -> dict:
    directory = Path(project).expanduser().resolve() / "benchmark_gold"
    return _reset_reference_directory(
        directory,
        reference_b=reference_b,
        original_a=original_a,
        project_binding=project_binding,
        brand_tokens=brand_tokens,
        reason=reason,
        archive=archive,
    )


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
    require(metric in ALL_CATALOG_METRICS, f"未知指标：{metric}")
    require(isinstance(document, dict), "document 须为 JSON 对象")
    project = Path(project).expanduser().resolve()
    directory = project / "benchmark_gold"
    existing = MetricGold(directory) if (directory / "manifest.json").exists() else None

    effective_binding = (
        project_binding
        if project_binding is not None
        else (existing.manifest.get("project_binding") if existing else None)
    )
    if existing:
        current_minimums = dict(existing.minimums)
        current_biz_mins = {m: current_minimums[m] for m in BUSINESS_METRIC_NAMES}
        current_ui_min = current_minimums.get(UI_SUITE_METRIC)
        current_reason = existing.minimums_reason
        current_per_metric = dict(existing.minimums_per_metric_reasons)
        current_biz_per = {
            k: v for k, v in current_per_metric.items() if k in BUSINESS_METRIC_NAMES
        }
        current_ui_per = current_per_metric.get(UI_SUITE_METRIC)
        needs_ui_min_init = metric == UI_SUITE_METRIC and UI_SUITE_METRIC not in current_minimums
        if (
            "minimums" in document
            or "minimums_reason" in document
            or "minimums_per_metric_reasons" in document
            or needs_ui_min_init
        ):
            if "minimums" in document:
                raw_doc_mins = document["minimums"]
                if isinstance(raw_doc_mins, dict):
                    new_minimums = dict(raw_doc_mins)
                    if metric == UI_SUITE_METRIC and set(new_minimums) == {UI_SUITE_METRIC}:
                        new_minimums = {
                            **current_biz_mins,
                            UI_SUITE_METRIC: new_minimums[UI_SUITE_METRIC],
                        }
                    elif metric == UI_SUITE_METRIC and UI_SUITE_METRIC not in new_minimums:
                        new_minimums[UI_SUITE_METRIC] = (
                            current_ui_min if current_ui_min is not None else DEFAULT_UI_MINIMUM
                        )
                    elif (
                        metric in BUSINESS_METRIC_NAMES
                        and UI_SUITE_METRIC not in new_minimums
                        and current_ui_min is not None
                    ):
                        new_minimums[UI_SUITE_METRIC] = current_ui_min
                else:
                    new_minimums = raw_doc_mins
            else:
                new_minimums = dict(current_minimums)
                if needs_ui_min_init:
                    new_minimums[UI_SUITE_METRIC] = DEFAULT_UI_MINIMUM

            new_reason = document.get("minimums_reason", current_reason)
            if "minimums_per_metric_reasons" in document:
                raw_doc_per = document["minimums_per_metric_reasons"]
                if isinstance(raw_doc_per, dict):
                    new_per_metric = dict(raw_doc_per)
                    if metric == UI_SUITE_METRIC:
                        for bk, bv in current_biz_per.items():
                            new_per_metric.setdefault(bk, bv)
                    elif current_ui_per is not None and UI_SUITE_METRIC not in new_per_metric:
                        new_per_metric[UI_SUITE_METRIC] = current_ui_per
                else:
                    new_per_metric = raw_doc_per
            else:
                new_per_metric = dict(current_per_metric)

            biz_locked = _has_ever_frozen_business_metrics(existing.manifest)
            ui_locked = _has_ever_frozen_ui_metric(existing.manifest)
            cleaned_new_reason = _clean_reason(new_reason)
            cleaned_new_per = (
                _clean_per_metric_reasons(new_per_metric)
                if isinstance(new_per_metric, dict)
                else new_per_metric
            )
            if isinstance(new_minimums, dict):
                new_biz_mins = {m: new_minimums.get(m) for m in BUSINESS_METRIC_NAMES}
                new_ui_min = new_minimums.get(UI_SUITE_METRIC)
            else:
                new_biz_mins = None
                new_ui_min = None
            if isinstance(cleaned_new_per, dict):
                new_biz_per = {
                    k: v for k, v in cleaned_new_per.items() if k in BUSINESS_METRIC_NAMES
                }
                new_ui_per = cleaned_new_per.get(UI_SUITE_METRIC)
            else:
                new_biz_per = cleaned_new_per
                new_ui_per = cleaned_new_per

            reason_changed = cleaned_new_reason != current_reason
            biz_relies_on_reason = current_biz_mins != DEFAULT_MINIMUMS
            ui_relies_on_reason = (
                current_ui_min is not None
                and current_ui_min < DEFAULT_UI_MINIMUM
                and current_ui_per is None
            )
            if biz_locked:
                biz_mins_changed = new_biz_mins != current_biz_mins
                biz_per_changed = new_biz_per != current_biz_per
                reason_allowed_for_ui = (
                    reason_changed
                    and not biz_relies_on_reason
                    and not ui_locked
                    and isinstance(new_ui_min, int)
                    and type(new_ui_min) is int
                    and new_ui_min < DEFAULT_UI_MINIMUM
                )
                if biz_mins_changed or biz_per_changed or (reason_changed and not reason_allowed_for_ui):
                    require(
                        False,
                        "存在已冻结或历史已冻结指标时不能修改 minimums 配置",
                    )
            if ui_locked:
                ui_min_changed = new_ui_min != current_ui_min
                ui_per_changed = new_ui_per != current_ui_per
                reason_allowed_for_biz = (
                    reason_changed
                    and not ui_relies_on_reason
                    and not biz_locked
                    and new_biz_mins != DEFAULT_MINIMUMS
                )
                if ui_min_changed or ui_per_changed or (reason_changed and not reason_allowed_for_biz):
                    require(
                        False,
                        "存在已冻结或历史已冻结 UI 指标时不能修改 UI minimums 配置",
                    )

            validated_minimums = validate_minimums(
                new_minimums,
                new_reason,
                per_metric_reasons=new_per_metric if new_per_metric else None,
                project_binding=effective_binding,
            )
            validated_reason = cleaned_new_reason
            validated_per_metric = _clean_per_metric_reasons(new_per_metric)
        else:
            validated_minimums = current_minimums
            validated_reason = current_reason
            validated_per_metric = current_per_metric
        manifest = copy.deepcopy(existing.manifest)
        manifest["minimums"] = validated_minimums
        manifest["minimums_reason"] = validated_reason
        manifest["minimums_per_metric_reasons"] = validated_per_metric
        if "gui_coverage_reason" in document:
            new_gui_reason = _clean_reason(document.get("gui_coverage_reason"))
            if new_gui_reason != existing.gui_coverage_reason:
                require(
                    not _has_frozen_metrics(existing.manifest),
                    "存在已冻结指标时不能修改 gui_coverage_reason 配置",
                )
            if new_gui_reason is not None:
                _validate_meaningful_rationale(new_gui_reason, "gui_coverage_reason")
            manifest["gui_coverage_reason"] = new_gui_reason
        if "ui_coverage_reason" in document:
            new_ui_reason = _clean_reason(document.get("ui_coverage_reason"))
            if new_ui_reason != existing.ui_coverage_reason:
                require(
                    not _has_frozen_metrics(existing.manifest),
                    "存在已冻结指标时不能修改 ui_coverage_reason 配置",
                )
            if new_ui_reason is not None:
                _validate_meaningful_rationale(new_ui_reason, "ui_coverage_reason")
            manifest["ui_coverage_reason"] = new_ui_reason
    else:
        if "minimums" in document:
            raw_doc_mins = document["minimums"]
            if metric == UI_SUITE_METRIC and isinstance(raw_doc_mins, dict):
                if set(raw_doc_mins) == {UI_SUITE_METRIC}:
                    raw_minimums = {
                        **DEFAULT_MINIMUMS,
                        UI_SUITE_METRIC: raw_doc_mins[UI_SUITE_METRIC],
                    }
                elif UI_SUITE_METRIC not in raw_doc_mins:
                    raw_minimums = {**raw_doc_mins, UI_SUITE_METRIC: DEFAULT_UI_MINIMUM}
                else:
                    raw_minimums = dict(raw_doc_mins)
            else:
                raw_minimums = raw_doc_mins
        elif metric == UI_SUITE_METRIC:
            raw_minimums = {**DEFAULT_MINIMUMS, UI_SUITE_METRIC: DEFAULT_UI_MINIMUM}
        else:
            raw_minimums = dict(DEFAULT_MINIMUMS)
        raw_reason = document.get("minimums_reason")
        raw_per_metric = document.get("minimums_per_metric_reasons")
        validated_minimums = validate_minimums(
            raw_minimums,
            raw_reason,
            per_metric_reasons=raw_per_metric,
            project_binding=effective_binding,
        )
        validated_reason = _clean_reason(raw_reason)
        validated_per_metric = _clean_per_metric_reasons(raw_per_metric)
        gui_reason = _clean_reason(document.get("gui_coverage_reason"))
        if gui_reason is not None:
            _validate_meaningful_rationale(gui_reason, "gui_coverage_reason")
        ui_reason = _clean_reason(document.get("ui_coverage_reason"))
        if ui_reason is not None:
            _validate_meaningful_rationale(ui_reason, "ui_coverage_reason")
        default_gold_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", project.name).strip("_.-") or "APP_GOLD"
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "format": FORMAT,
            "gold_id": document.get("gold_id", default_gold_id),
            "version": document.get("version", DEFAULT_VERSION),
            "minimums": validated_minimums,
            "minimums_reason": validated_reason,
            "minimums_per_metric_reasons": validated_per_metric,
            "gui_coverage_reason": gui_reason,
            "ui_coverage_reason": ui_reason,
            "role_equivalence": copy.deepcopy(ROLE_GROUPS),
            "normalization": {"dynamic_text": [], "ignore_identifiers": []},
            "brand_tokens": [],
            "reference_b": None,
            "original_a": None,
            "project_binding": None,
            "metrics": {},
            "created_at": now(),
        }

    identifier(manifest["gold_id"])
    raw_version = document.get("version", DEFAULT_VERSION)
    require(isinstance(raw_version, str) and bool(raw_version.strip()), "version 须为非空字符串")
    version = raw_version.strip()
    previous = manifest["metrics"].get(metric)
    prev_frozen_versions = _metric_frozen_versions(previous)
    require(
        version not in prev_frozen_versions,
        f"冻结指标不可原地覆盖历史冻结版本 {version}；请在输入 JSON 中指定新的 version",
    )

    if reference_b is not None:
        require(isinstance(reference_b, dict) and bool(reference_b.get("app_sha256")), "reference_b 身份无效")
        existing_ref_b = manifest.get("reference_b")
        other_locked = any(
            m != metric and meta.get("status") in {"validated", "frozen"}
            for m, meta in manifest.get("metrics", {}).items()
        )
        if isinstance(existing_ref_b, dict) and existing_ref_b.get("app_sha256") and other_locked:
            require(
                reference_b["app_sha256"] == existing_ref_b["app_sha256"]
                and reference_b.get("bundle_id") == existing_ref_b.get("bundle_id"),
                "已有其他指标绑定到不同 reference_b，无法替换 manifest.reference_b",
            )
        manifest["reference_b"] = copy.deepcopy(reference_b)

    if original_a is not None:
        require(isinstance(original_a, dict), "original_a 须为对象")
        manifest["original_a"] = copy.deepcopy(original_a)

    if project_binding is not None:
        require(isinstance(project_binding, dict), "project_binding 须为对象")
        manifest["project_binding"] = copy.deepcopy(project_binding)

    if "normalization" in document and document["normalization"] is not None:
        new_norm = _validate_normalization_config(document["normalization"])
        current_norm = manifest.get("normalization") or {"dynamic_text": [], "ignore_identifiers": []}
        if existing and new_norm != current_norm:
            require(
                not _has_frozen_metrics(existing.manifest),
                "存在已冻结指标时不能修改全局 normalization 配置",
            )
        manifest["normalization"] = new_norm

    merged_brands = _merge_brand_tokens(
        manifest.get("brand_tokens"),
        document.get("brand_tokens"),
        brand_tokens,
        reference_b,
    )
    manifest["brand_tokens"] = merged_brands

    raw_cases = copy.deepcopy(document.get("cases"))
    require(isinstance(raw_cases, list), "document JSON 须包含 cases 数组")
    catalog = {
        "schema_version": SCHEMA_VERSION,
        "metric": metric,
        "version": version,
        "cases": raw_cases,
        "references": copy.deepcopy(document.get("references", [])),
    }
    for case in raw_cases:
        validate_case(case, metric)
        case["metric"] = metric
        case["test"] = f"suites/{metric}/" + case["test"]

    catalogs = {**(existing.catalogs if existing else {}), metric: catalog}
    validate_catalogs(catalogs, minimums=validated_minimums)

    pruned_ui_doc = None
    pruned_ui_ids: list[str] = []
    if existing and existing.ui_checks is not None:
        old_metric_case_ids = {
            c["id"] for c in existing.catalogs.get(metric, {}).get("cases", [])
        }
        new_metric_case_ids = {c["id"] for c in raw_cases}
        removed_case_ids = old_metric_case_ids - new_metric_case_ids
        kept_ui_checks = []
        for chk in existing.ui_checks.get("checks", []):
            chk_case_id = chk.get("case_id")
            stale_for_metric = (
                chk_case_id in removed_case_ids
                or (
                    chk.get("metric") == metric
                    and chk_case_id is not None
                    and chk_case_id not in new_metric_case_ids
                )
            )
            if stale_for_metric:
                pruned_ui_ids.append(chk["id"])
            else:
                kept_ui_checks.append(copy.deepcopy(chk))
        candidate_ui_doc = {**copy.deepcopy(existing.ui_checks), "checks": kept_ui_checks}
        all_new_case_ids = {c["id"] for cat in catalogs.values() for c in cat["cases"]}
        _validate_ui_checks_v2_strict(
            candidate_ui_doc,
            gold_dir=directory,
            valid_case_ids=all_new_case_ids,
        )
        if pruned_ui_ids:
            pruned_ui_doc = candidate_ui_doc

    invalidate_f2 = False
    if metric == "F1" and "F2" in manifest["metrics"]:
        old_f1 = {c["id"]: c for c in (existing.catalogs.get("F1", {}).get("cases", []) if existing else [])}
        new_f1 = {c["id"]: c for c in raw_cases}
        refs = {s["f1_id"] for c in catalogs["F2"]["cases"] for s in c["steps"]}
        invalidate_f2 = any(old_f1.get(ref) != new_f1.get(ref) for ref in refs)
        require(
            not invalidate_f2 or manifest["metrics"]["F2"]["status"] != "frozen",
            "F1 变更影响已冻结 F2；先生成新版 F2，再修改其依赖 F1",
        )

    stage = project / "replica/work/gold-staging" / uuid.uuid4().hex
    stage.mkdir(parents=True)
    try:
        suite = stage / "suites" / metric
        suite.mkdir(parents=True)
        files = document.get("files", {})
        require(isinstance(files, dict), "files 须为包内目标路径到项目相对来源路径的映射")
        for target, source in files.items():
            source_path = relative_file(project, source)
            require(source_path.is_file(), f"测试或 fixture 来源不存在：{source}")
            destination = relative_file(suite, target)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, destination)
        for case in raw_cases:
            validate_test_node(
                stage,
                case["test"],
                metric=metric,
                forbid_business_ui_checkpoint=True,
            )
        if metric == UI_SUITE_METRIC and existing is not None:
            for biz_metric in BUSINESS_METRIC_NAMES:
                biz_cat = existing.catalogs.get(biz_metric)
                if not isinstance(biz_cat, dict):
                    continue
                for biz_case in biz_cat.get("cases", []):
                    validate_test_node(
                        directory,
                        biz_case["test"],
                        metric=biz_metric,
                        forbid_business_ui_checkpoint=True,
                    )
        validate_suite_execution_coverage(
            catalogs,
            base_for_metric=lambda m: stage if m == metric else directory,
            gui_coverage_reason=manifest.get("gui_coverage_reason"),
        )
        # Validate project-root data-interfaces.json upfront before mutating benchmark_gold/.
        project_di = project / DATA_INTERFACES_FILENAME
        if project_di.is_file():
            load_and_validate_data_interfaces(project_di)
            gold_di = directory / DATA_INTERFACES_FILENAME
            if (
                existing is not None
                and _has_frozen_metrics(existing.manifest)
                and (not gold_di.is_file() or sha256(gold_di) != sha256(project_di))
            ):
                require(
                    False,
                    "存在已冻结指标时不能修改 data-interfaces.json 契约；请先使用 reset-reference 或在独立版本中更新",
                )

        if previous:
            # Archive previous metric revision OUTSIDE benchmark_gold/ to prevent export bloat.
            archive = project / "replica/gold-history" / metric / uuid.uuid4().hex
            archive.mkdir(parents=True, exist_ok=True)
            shutil.copy2(directory / f"metrics/{metric}.json", archive / "catalog.json")
            old_suite = directory / "suites" / metric
            if old_suite.is_dir():
                shutil.copytree(old_suite, archive / "suite")
            if pruned_ui_ids and (directory / "ui_checks.json").is_file():
                shutil.copy2(directory / "ui_checks.json", archive / "ui_checks.json")

        target_suite = directory / "suites" / metric
        if target_suite.exists():
            shutil.rmtree(target_suite)
        target_suite.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(suite), target_suite)
        write_json(directory / f"metrics/{metric}.json", catalog)
        manifest["metrics"][metric] = {
            "version": version,
            "status": "draft",
            "definition_sha256": digest(catalog),
            "suite_files": inventory(target_suite, exclude_names=_SUITE_EXCLUDE_NAMES),
            "case_count": len(raw_cases),
            "frozen_versions": prev_frozen_versions,
        }
        bumped_version = (
            version
            if (previous is not None and previous.get("version") != version)
            or ("version" in document and version != manifest.get("version"))
            else None
        )
        manifest["version"] = _select_manifest_version(
            manifest.get("version"),
            [meta.get("version", "") for meta in manifest["metrics"].values()],
            bumped_version=bumped_version,
        )

        validation_file = directory / f"validation/{metric}.json"
        if validation_file.exists():
            validation_file.unlink()
        evidence_dir = directory / "evidence" / metric_evidence_subdir(metric)
        if evidence_dir.exists():
            shutil.rmtree(evidence_dir)

        if pruned_ui_doc is not None:
            write_json(directory / "ui_checks.json", pruned_ui_doc)
            ui_ev_root = directory / "evidence" / "ui"
            for stale_cid in pruned_ui_ids:
                stale_ev = ui_ev_root / stale_cid
                if stale_ev.is_dir():
                    shutil.rmtree(stale_ev)
                elif stale_ev.exists():
                    stale_ev.unlink()

        if invalidate_f2:
            manifest["metrics"]["F2"]["status"] = "draft"
            f2_validation = directory / "validation/F2.json"
            if f2_validation.exists():
                f2_validation.unlink()
            f2_evidence = directory / "evidence/F2"
            if f2_evidence.exists():
                shutil.rmtree(f2_evidence)

        _sync_project_data_interfaces(
            project,
            directory,
            existing_manifest=existing.manifest if existing else None,
        )
        seal(directory, manifest)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return MetricGold(directory).summary()


def _resolve_import_source(raw, project: Path, gold_dir: Path) -> Path:
    if isinstance(raw, dict) and isinstance(raw.get("path"), str):
        raw = raw["path"]
    require(isinstance(raw, (str, Path)) and bool(str(raw).strip()), "证据来源路径无效")
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        resolved = candidate.resolve()
        require(resolved.is_file(), f"证据来源文件不存在：{resolved}")
        return resolved
    rel_str = str(raw)
    proj_path = relative_file(project, rel_str)
    if proj_path.is_file():
        return proj_path
    gold_path = relative_file(gold_dir, rel_str)
    require(gold_path.is_file(), f"证据来源文件不存在：{rel_str}")
    return gold_path


def _load_ax_document(raw, project: Path, gold_dir: Path) -> dict:
    if isinstance(raw, dict) and isinstance(raw.get("roots"), list):
        return raw
    src_path = _resolve_import_source(raw, project, gold_dir)
    doc = read_json(src_path)
    require(isinstance(doc, dict) and isinstance(doc.get("roots"), list), f"AX 快照缺少 roots：{src_path}")
    return doc


def _sanitize_staged_path_field(raw_value: str) -> str:
    """Redact host filesystem directory prefixes down to basename for staged Gold AX metadata."""
    if not raw_value.strip():
        return raw_value
    if (
        raw_value.startswith(("/", "~"))
        or "/" in raw_value
        or "\\" in raw_value
        or Path(raw_value).is_absolute()
    ):
        normalized = raw_value.replace("\\", "/").rstrip("/")
        return Path(normalized).name or "redacted"
    return raw_value


def _sanitize_staged_ax_document(doc: dict) -> dict:
    """Scrub host absolute paths from an AX snapshot before writing to benchmark_gold/evidence/ui/."""
    clean = copy.deepcopy(doc)
    for top_key in ("app_path", "capture_path"):
        val = clean.get(top_key)
        if isinstance(val, str):
            clean[top_key] = _sanitize_staged_path_field(val)
    for list_key in ("windows", "captured_windows"):
        entries = clean.get(list_key)
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                for path_key in ("capture_path", "app_path"):
                    val = entry.get(path_key)
                    if isinstance(val, str):
                        entry[path_key] = _sanitize_staged_path_field(val)
    return clean


def _stage_ax_source(raw, dest_file: Path, project: Path, gold_dir: Path) -> tuple[dict, str]:
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(raw, dict) and isinstance(raw.get("roots"), list):
        sanitized = _sanitize_staged_ax_document(raw)
        write_json(dest_file, sanitized)
        return sanitized, sha256(dest_file)
    src_path = _resolve_import_source(raw, project, gold_dir)
    doc = read_json(src_path)
    require(isinstance(doc, dict) and isinstance(doc.get("roots"), list), f"AX 快照缺少 roots：{src_path}")
    sanitized = _sanitize_staged_ax_document(doc)
    write_json(dest_file, sanitized)
    return sanitized, sha256(dest_file)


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
    """Import or merge v2 S1/U1/U2 UI reference checks into `benchmark_gold/ui_checks.json`."""
    require(isinstance(document, dict), "ui-checks document 须为 JSON 对象")
    if "schema_version" in document:
        require(
            document["schema_version"] == UI_CHECKS_SCHEMA_VERSION,
            f"ui-checks document schema_version 须为 {UI_CHECKS_SCHEMA_VERSION}",
        )
    if "format" in document:
        require(
            document["format"] == UI_CHECKS_FORMAT,
            f"ui-checks document format 须为 {UI_CHECKS_FORMAT!r}",
        )
    if "merge" in document:
        require(isinstance(document["merge"], bool), "ui-checks document merge 须为布尔值")
    if merge is not None:
        require(isinstance(merge, bool), "merge 参数须为布尔值")
    if capture_source is not None:
        require(
            capture_source in {"manual", "auto_capture"},
            f"capture_source 无效：{capture_source!r}",
        )
    effective_merge = merge if merge is not None else bool(document.get("merge", False))
    raw_checks = document.get("checks")
    require(isinstance(raw_checks, list), "ui-checks document 须包含 checks 数组")
    if metric_scope is not None:
        require(metric_scope in ALL_CATALOG_METRICS, f"未知 metric_scope：{metric_scope}")

    project = Path(project).expanduser().resolve()
    directory = project / "benchmark_gold"
    require((directory / "manifest.json").is_file(), "请先生成至少一个指标目录后再配置 ui_checks")
    existing = MetricGold(directory)
    manifest = copy.deepcopy(existing.manifest)
    has_frozen = _has_frozen_metrics(manifest)

    if metric_scope is not None:
        require(metric_scope in existing.catalogs, f"尚未生成指标：{metric_scope}")
        require(
            manifest["metrics"][metric_scope]["status"] != "frozen",
            f"已冻结指标 {metric_scope} 不可改写 ui_checks",
        )
    else:
        require(manifest.get("status") != "frozen", "已冻结 Gold 不可改写 ui_checks")

    current_u2_cfg = (
        copy.deepcopy(existing.ui_checks["u2"])
        if isinstance(existing.ui_checks, dict) and isinstance(existing.ui_checks.get("u2"), dict)
        else default_u2_config()
    )
    if "u2" in document:
        _validate_ui_checks_v2_strict({
            "schema_version": UI_CHECKS_SCHEMA_VERSION,
            "format": UI_CHECKS_FORMAT,
            "u2": document["u2"],
            "checks": [],
        })
        u2_cfg = {**default_u2_config(), **copy.deepcopy(document["u2"])}
        u2_cfg["weights"] = dict(U2_WEIGHTS)
        u2_cfg["normalization"] = dict(U2_NORMALIZATION)
        if has_frozen and u2_cfg != current_u2_cfg:
            require(False, "存在已冻结指标时不能修改全局 u2 配置")
    else:
        u2_cfg = current_u2_cfg

    if "normalization" in document and document["normalization"] is not None:
        new_norm = _validate_normalization_config(document["normalization"])
        current_norm = manifest.get("normalization") or {"dynamic_text": [], "ignore_identifiers": []}
        if has_frozen and new_norm != current_norm:
            require(False, "存在已冻结指标时不能修改全局 normalization 配置")
        manifest["normalization"] = new_norm
    normalization = manifest.get("normalization") or {}

    if reference_b is not None:
        require(isinstance(reference_b, dict) and bool(reference_b.get("app_sha256")), "reference_b 身份无效")
        existing_ref_b = manifest.get("reference_b")
        any_locked = any(
            meta.get("status") in {"validated", "frozen"}
            for m, meta in manifest.get("metrics", {}).items()
            if m != metric_scope
        )
        if isinstance(existing_ref_b, dict) and existing_ref_b.get("app_sha256") and any_locked:
            require(
                reference_b["app_sha256"] == existing_ref_b["app_sha256"]
                and reference_b.get("bundle_id") == existing_ref_b.get("bundle_id"),
                "ui-checks 的 reference_b 与已验证指标不一致",
            )
        manifest["reference_b"] = copy.deepcopy(reference_b)

    if original_a is not None:
        require(isinstance(original_a, dict), "original_a 须为对象")
        manifest["original_a"] = copy.deepcopy(original_a)

    if project_binding is not None:
        require(isinstance(project_binding, dict), "project_binding 须为对象")
        manifest["project_binding"] = copy.deepcopy(project_binding)

    eff_brand_tokens = _merge_brand_tokens(
        manifest.get("brand_tokens"),
        document.get("brand_tokens"),
        brand_tokens,
        manifest.get("reference_b"),
    )
    manifest["brand_tokens"] = eff_brand_tokens

    case_to_metric = {
        case["id"]: m for m, cat in existing.catalogs.items() for case in cat["cases"]
    }
    frozen_metrics = {
        m for m, meta in manifest.get("metrics", {}).items()
        if isinstance(meta, dict) and meta.get("status") == "frozen"
    }
    existing_checks = (
        copy.deepcopy(existing.ui_checks.get("checks", []))
        if isinstance(existing.ui_checks, dict)
        else []
    )
    existing_by_id = {c["id"]: c for c in existing_checks}
    frozen_existing_ids = {
        c["id"]: owner
        for c in existing_checks
        if (owner := _check_owner_metric(c, case_to_metric)) in frozen_metrics
    }

    stage = project / "replica/work/gold-ui-staging" / uuid.uuid4().hex
    stage.mkdir(parents=True)
    try:
        built_checks: list[dict] = []
        staged_dirs: dict[str, Path] = {}
        seen_new_ids: set[str] = set()

        for entry in raw_checks:
            require(isinstance(entry, dict), "ui_checks 条目须为 JSON 对象")
            cid = identifier(entry.get("id"))
            require(cid not in seen_new_ids, f"重复的 UI 检查点 id：{cid}")
            seen_new_ids.add(cid)

            if "source" in entry and entry["source"] is not None:
                require(
                    entry["source"] in {"manual", "auto_capture"},
                    f"UI 检查点 {cid} source 无效：{entry['source']!r}",
                )

            existing_frozen_owner = frozen_existing_ids.get(cid)
            if existing_frozen_owner is not None and (metric_scope is not None or effective_merge):
                require(
                    False,
                    f"已冻结指标 {existing_frozen_owner} 不可改写 ui_checks（检查点 {cid}）",
                )

            case_id = entry.get("case_id")
            if metric_scope is not None and entry.get("metric") is not None:
                require(
                    entry["metric"] == metric_scope,
                    f"UI 检查点 {cid} 的 metric ({entry['metric']}) 与指定的 metric_scope ({metric_scope}) 不一致",
                )
            metric = entry.get("metric") if entry.get("metric") is not None else metric_scope
            if case_id is not None:
                require(case_id in case_to_metric, f"UI 检查点 {cid} 引用了未知用例：{case_id}")
                owner_metric = case_to_metric[case_id]
                if metric is None:
                    metric = owner_metric
                else:
                    require(metric == owner_metric, f"UI 检查点 {cid} 的 metric ({metric}) 与用例归属 ({owner_metric}) 不一致")
            if metric is not None:
                require(metric in ALL_CATALOG_METRICS, f"UI 检查点 {cid} metric 无效：{metric}")
                if existing_frozen_owner is None and metric in frozen_metrics:
                    require(False, f"已冻结指标 {metric} 不可改写 ui_checks")

            label = str(entry.get("label") or "")
            ev_stage_dir = stage / "evidence" / "ui" / cid
            ev_stage_dir.mkdir(parents=True, exist_ok=True)
            staged_dirs[cid] = ev_stage_dir

            # 1. S1 (AX snapshot -> Semantic S1 v2 assertions)
            if entry.get("s1") is not None:
                require(isinstance(entry["s1"], dict), f"UI 检查点 {cid} s1 须为对象")
            s1_raw = entry.get("s1") if isinstance(entry.get("s1"), dict) else {}
            if s1_raw.get("status") is not None:
                require(
                    s1_raw["status"] in {"applicable", "not_applicable"},
                    f"UI 检查点 {cid} s1.status 无效：{s1_raw['status']!r}",
                )
            ax_src = entry.get("ax")
            if ax_src is None:
                ax_src = s1_raw.get("ax")
            if ax_src is None and isinstance(s1_raw.get("evidence"), dict):
                ax_src = s1_raw["evidence"].get("ax")
            ax_doc = None
            ax_sha = None
            ax_rel = f"evidence/ui/{cid}/reference_b.ax.json"
            if ax_src is not None:
                if s1_raw.get("status") == "not_applicable":
                    ax_doc = _load_ax_document(ax_src, project, directory)
                else:
                    ax_doc, ax_sha = _stage_ax_source(
                        ax_src, ev_stage_dir / "reference_b.ax.json", project, directory
                    )

            has_explicit_assertions = "assertions" in s1_raw and s1_raw["assertions"] is not None
            if s1_raw.get("status") == "not_applicable":
                s1_block = {
                    "schema_version": S1_SCHEMA_VERSION,
                    "mode": S1_MODE,
                    "status": "not_applicable",
                    "reason": s1_raw.get("reason", "not_applicable"),
                    "assertions": [],
                }
            elif ax_doc is not None:
                if has_explicit_assertions:
                    require(
                        isinstance(s1_raw["assertions"], list) and len(s1_raw["assertions"]) > 0,
                        f"UI 检查点 {cid} s1 为 applicable 时 assertions 不能为空",
                    )
                    assertions = copy.deepcopy(s1_raw["assertions"])
                    s1_block = {
                        "schema_version": S1_SCHEMA_VERSION,
                        "mode": S1_MODE,
                        "status": "applicable",
                        "assertions": assertions,
                        "evidence": {"ax": ax_rel, "sha256": ax_sha},
                    }
                else:
                    assertions = extract_s1_assertions(
                        ax_doc,
                        normalization=normalization,
                        brand_tokens=eff_brand_tokens,
                    )
                    if not assertions:
                        staged_ax_file = ev_stage_dir / "reference_b.ax.json"
                        if staged_ax_file.exists():
                            staged_ax_file.unlink()
                        s1_block = {
                            "schema_version": S1_SCHEMA_VERSION,
                            "mode": S1_MODE,
                            "status": "not_applicable",
                            "reason": s1_raw.get("reason", "empty_extracted_assertions"),
                            "assertions": [],
                        }
                    else:
                        s1_block = {
                            "schema_version": S1_SCHEMA_VERSION,
                            "mode": S1_MODE,
                            "status": "applicable",
                            "assertions": assertions,
                            "evidence": {"ax": ax_rel, "sha256": ax_sha},
                        }
            elif s1_raw.get("status") == "applicable":
                require(
                    isinstance(s1_raw.get("assertions"), list) and len(s1_raw["assertions"]) > 0,
                    f"UI 检查点 {cid} s1 为 applicable 但缺少 ax 或非空 assertions",
                )
                s1_block = {
                    "schema_version": S1_SCHEMA_VERSION,
                    "mode": S1_MODE,
                    "status": "applicable",
                    "assertions": copy.deepcopy(s1_raw["assertions"]),
                }
            else:
                s1_block = {
                    "schema_version": S1_SCHEMA_VERSION,
                    "mode": S1_MODE,
                    "status": "not_applicable",
                    "reason": s1_raw.get("reason", "no_ax_evidence"),
                    "assertions": [],
                }

            # 2. U1 (response timeliness + before/after state transition)
            if entry.get("u1") is not None:
                require(isinstance(entry["u1"], dict), f"UI 检查点 {cid} u1 须为对象")
            u1_raw = entry.get("u1") if isinstance(entry.get("u1"), dict) else {}
            if u1_raw.get("status") is not None:
                require(
                    u1_raw["status"] in {"applicable", "not_applicable"},
                    f"UI 检查点 {cid} u1.status 无效：{u1_raw['status']!r}",
                )
            before_ax_src = entry.get("before_ax") if entry.get("before_ax") is not None else u1_raw.get("before_ax")
            before_ax_doc = None
            before_ax_meta = None
            if before_ax_src is not None and u1_raw.get("status") != "not_applicable":
                before_rel = f"evidence/ui/{cid}/before.ax.json"
                before_ax_doc, before_sha = _stage_ax_source(
                    before_ax_src, ev_stage_dir / "before.ax.json", project, directory
                )
                before_ax_meta = {"path": before_rel, "sha256": before_sha}

            state_changed = entry.get("state_changed")
            if state_changed is None:
                state_changed = u1_raw.get("state_changed")
            if state_changed is None and before_ax_doc is not None and ax_doc is not None:
                state_changed = _ax_semantic_digest(
                    before_ax_doc, normalization=normalization
                ) != _ax_semantic_digest(ax_doc, normalization=normalization)

            state_change_reason = entry.get("state_change_reason")
            if state_change_reason is None:
                state_change_reason = u1_raw.get("state_change_reason")
            if state_change_reason is not None:
                require(
                    isinstance(state_change_reason, str) and bool(state_change_reason.strip()),
                    f"UI 检查点 {cid} u1.state_change_reason 须为非空字符串",
                )
                state_change_reason = state_change_reason.strip()

            window_ms = u1_raw.get("window_ms", entry.get("window_ms"))
            observed_response_ms = u1_raw.get(
                "observed_response_ms",
                u1_raw.get(
                    "response_ms",
                    entry.get("observed_response_ms", entry.get("response_ms")),
                ),
            )
            has_u1_evidence = (
                observed_response_ms is not None
                or before_ax_meta is not None
                or isinstance(state_changed, bool)
                or state_change_reason is not None
            )
            if u1_raw.get("status") == "not_applicable":
                u1_block = {
                    "status": "not_applicable",
                    "reason": u1_raw.get("reason", "not_applicable"),
                }
            elif u1_raw.get("status") == "applicable" or has_u1_evidence:
                require(
                    has_u1_evidence,
                    f"UI 检查点 {cid} u1 为 applicable 时须提供 observed_response_ms、before_ax 或 state_changed 证据",
                )
                u1_block = {
                    "status": "applicable",
                    "window_ms": 2000 if window_ms is None else window_ms,
                    "observed_response_ms": observed_response_ms,
                    "capture_method": u1_raw.get("capture_method", entry.get("capture_method", "before_after_ax")),
                }
                if before_ax_meta is not None:
                    u1_block["before_ax"] = before_ax_meta
                if isinstance(state_changed, bool):
                    u1_block["state_changed"] = state_changed
                if state_change_reason is not None:
                    u1_block["state_change_reason"] = state_change_reason
            else:
                u1_block = {
                    "status": "not_applicable",
                    "reason": u1_raw.get("reason", "no_u1_config"),
                }

            # 3. U2 (reference window PNG screenshots)
            if entry.get("u2") is not None:
                require(isinstance(entry["u2"], dict), f"UI 检查点 {cid} u2 须为对象")
            u2_raw = entry.get("u2") if isinstance(entry.get("u2"), dict) else {}
            if u2_raw.get("status") is not None:
                require(
                    u2_raw["status"] in {"applicable", "not_applicable"},
                    f"UI 检查点 {cid} u2.status 无效：{u2_raw['status']!r}",
                )
            raw_images = entry.get("screenshots")
            if raw_images is None:
                raw_images = entry.get("images")
            if raw_images is None:
                raw_images = u2_raw.get("reference_images")
            if raw_images is None:
                raw_images = u2_raw.get("screenshots")
            if raw_images is None:
                raw_images = u2_raw.get("images")
            if isinstance(raw_images, (str, Path, dict)):
                raw_images = [raw_images]

            if u2_raw.get("status") == "not_applicable":
                u2_block = {
                    "status": "not_applicable",
                    "reason": u2_raw.get("reason", "not_applicable"),
                    "reference_images": [],
                }
            elif isinstance(raw_images, list) and raw_images:
                ref_images = []
                for idx, img_item in enumerate(raw_images):
                    src_img = _resolve_import_source(img_item, project, directory)
                    suffix = src_img.suffix.lower() or ".png"
                    filename = f"window_{idx}{suffix}"
                    dst_img = ev_stage_dir / filename
                    shutil.copy2(src_img, dst_img)
                    ref_images.append({
                        "path": f"evidence/ui/{cid}/{filename}",
                        "sha256": sha256(dst_img),
                        "format": suffix.lstrip(".") or "png",
                    })
                u2_block = {
                    "status": "applicable",
                    "reference_images": ref_images,
                }
            elif u2_raw.get("status") == "applicable":
                require(False, f"UI 检查点 {cid} u2 为 applicable 时 reference_images 须为非空数组")
            else:
                u2_block = {
                    "status": "not_applicable",
                    "reason": u2_raw.get("reason", "no_reference_images"),
                    "reference_images": [],
                }

            built_entry = {
                "id": cid,
                "case_id": case_id,
                "metric": metric,
                "label": label,
                "s1": s1_block,
                "u1": u1_block,
                "u2": u2_block,
            }
            entry_source = capture_source if capture_source is not None else entry.get("source")
            if entry_source is not None:
                built_entry["source"] = entry_source

            if existing_frozen_owner is not None:
                # Non-merge global replacement: allow re-submitting a frozen check ONLY if strictly unchanged;
                # never overwrite its stored definition or evidence directory.
                require(
                    _semantic_check_payload(built_entry) == _semantic_check_payload(existing_by_id[cid]),
                    f"已冻结指标 {existing_frozen_owner} 不可改写 ui_checks（检查点 {cid}）",
                )
                staged_dirs.pop(cid, None)
                continue

            built_checks.append(built_entry)

        if metric_scope is not None:
            if capture_source == "auto_capture":
                kept = [
                    c for c in existing_checks
                    if c["id"] in frozen_existing_ids
                    or (
                        not (
                            _check_owner_metric(c, case_to_metric) == metric_scope
                            and c.get("source") == "auto_capture"
                        )
                        and c["id"] not in seen_new_ids
                    )
                ]
            elif effective_merge:
                kept = [
                    c for c in existing_checks
                    if c["id"] in frozen_existing_ids or c["id"] not in seen_new_ids
                ]
            else:
                kept = [
                    c for c in existing_checks
                    if c["id"] in frozen_existing_ids
                    or (
                        _check_owner_metric(c, case_to_metric) != metric_scope
                        and c["id"] not in seen_new_ids
                    )
                ]
            final_checks = [*kept, *built_checks]
        elif effective_merge:
            kept = [
                c for c in existing_checks
                if c["id"] in frozen_existing_ids or c["id"] not in seen_new_ids
            ]
            final_checks = [*kept, *built_checks]
        else:
            preserved_frozen = [c for c in existing_checks if c["id"] in frozen_existing_ids]
            final_checks = [*preserved_frozen, *built_checks]

        final_doc = {
            "schema_version": UI_CHECKS_SCHEMA_VERSION,
            "format": UI_CHECKS_FORMAT,
            "u2": u2_cfg,
            "checks": final_checks,
        }
        # Validate schema before mutating benchmark_gold/evidence/ui/.
        _validate_ui_checks_v2_strict(final_doc, valid_case_ids=set(case_to_metric) if case_to_metric else None)

        ui_evidence_root = directory / "evidence" / "ui"
        ui_evidence_root.mkdir(parents=True, exist_ok=True)
        for cid, staged_dir in staged_dirs.items():
            dest_dir = ui_evidence_root / cid
            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            if any(staged_dir.iterdir()):
                shutil.move(str(staged_dir), dest_dir)

        active_ids = {c["id"] for c in final_checks}
        if ui_evidence_root.is_dir():
            for child in list(ui_evidence_root.iterdir()):
                if child.name not in active_ids:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()

        write_json(directory / "ui_checks.json", final_doc)
        _validate_ui_checks_v2_strict(final_doc, gold_dir=directory, valid_case_ids=set(case_to_metric) if case_to_metric else None)
        seal(directory, manifest)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return MetricGold(directory).summary()


def _require_gui_ui_lane_or_exemption(gold: MetricGold, *, action: str) -> None:
    if UI_SUITE_METRIC in gold.catalogs:
        return
    if not _is_gui_app_coverage(gold.execution_coverage):
        return
    exemption = gold.ui_coverage_reason or gold.gui_coverage_reason
    if exemption is not None:
        field_name = (
            "ui_coverage_reason"
            if gold.ui_coverage_reason is not None
            else "gui_coverage_reason"
        )
        _validate_meaningful_rationale(exemption, field_name)
        return
    require(
        False,
        f"当前 Gold 为 GUI 应用（F1/F2 包含 GUI 执行覆盖），{action}要求包含已冻结的独立 UI 套件"
        "（--metric UI，写入 metrics/UI.json 与 suites/UI/），"
        "或提供具体有效的 ui_coverage_reason（或 gui_coverage_reason）说明豁免原因",
    )


def freeze(project, metric=None, *, require_data_interfaces: bool = False) -> dict:
    project_path = Path(project).expanduser().resolve()
    path = project_path / "benchmark_gold"
    gold = MetricGold(path)
    if metric is not None:
        selected = [metric]
    else:
        _require_gui_ui_lane_or_exemption(gold, action="整包冻结 Benchmark Gold ")
        selected = (
            list(ALL_CATALOG_METRICS)
            if UI_SUITE_METRIC in gold.catalogs
            else list(BUSINESS_METRIC_NAMES)
        )
    for name in selected:
        require(name in ALL_CATALOG_METRICS, f"未知指标：{name}")
        require(name in gold.catalogs, f"尚未生成指标：{name}")
        minimum = gold.minimums.get(
            name,
            DEFAULT_UI_MINIMUM if name == UI_SUITE_METRIC else DEFAULT_MINIMUMS[name],
        )
        require(
            len(gold.catalogs[name]["cases"]) >= minimum,
            f"{name} 至少需要 {minimum} 个不重复用例",
        )
        require(
            gold.manifest["metrics"][name]["status"] in {"validated", "frozen"},
            f"{name} 尚未完成当前版本的验证",
        )
        if name == UI_SUITE_METRIC:
            require(
                bool(gold.ui_owned_checks()),
                "冻结 UI 套件要求 ui_checks.json 至少配置 1 个归属 UI 指标的检查点",
            )
        if name == "F2":
            f1_meta = gold.manifest["metrics"].get("F1")
            require(
                "F1" in gold.catalogs
                and isinstance(f1_meta, dict)
                and f1_meta.get("status") in {"validated", "frozen"},
                "冻结 F2 前，依赖的 F1 须至少已完成验证或冻结（当前 F1 尚未验证）",
            )
            if "F1" not in selected:
                gold.validation("F1")
            validate_catalogs(gold.catalogs, minimums=gold.minimums, bind_f1=True)
        gold.validation(name)

    _sync_project_data_interfaces(
        project_path,
        path,
        existing_manifest=gold.manifest,
    )
    if require_data_interfaces:
        require(
            (path / DATA_INTERFACES_FILENAME).is_file(),
            "冻结 Benchmark Gold 须在项目根目录提供有效的 data-interfaces.json 公开数据接口契约",
        )

    manifest = copy.deepcopy(gold.manifest)
    for name in selected:
        meta = manifest["metrics"][name]
        meta["status"] = "frozen"
        fvers = _metric_frozen_versions(meta)
        ver = meta.get("version")
        if isinstance(ver, str) and ver.strip() and ver.strip() not in fvers:
            fvers.append(ver.strip())
            fvers.sort()
        meta["frozen_versions"] = fvers
    seal(path, manifest)
    return MetricGold(path).summary()


def export(project, destination, *, require_data_interfaces: bool = False) -> dict:
    project_path = Path(project).expanduser().resolve()
    path = project_path / "benchmark_gold"
    gold = MetricGold(path, formal=True)
    _require_gui_ui_lane_or_exemption(gold, action="导出 Benchmark Gold ")
    project_di = project_path / DATA_INTERFACES_FILENAME
    gold_di = path / DATA_INTERFACES_FILENAME
    if project_di.is_file():
        load_and_validate_data_interfaces(project_di)
        require(
            gold_di.is_file() and sha256(gold_di) == sha256(project_di),
            "项目根目录 data-interfaces.json 与已冻结 Benchmark Gold 不一致；请先重新验证并冻结后再导出",
        )
    if require_data_interfaces:
        require(
            gold_di.is_file(),
            "导出 Benchmark Gold 须包含已锚定的 data-interfaces.json 公开数据接口契约",
        )
    destination = Path(destination).expanduser().resolve()
    require(not destination.is_relative_to(path), "导出文件须位于 Gold 包外")
    require(not destination.exists(), "导出目标已存在，请使用新文件保留历史")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative in sorted(["manifest.json", *gold.manifest["files"]]):
            archive.write(relative_file(path, relative), arcname="benchmark_gold/" + relative)
    summary = gold.summary()
    return {
        "status": "exported",
        "path": str(destination),
        "sha256": sha256(destination),
        "metrics": summary["metrics"],
        "ui_suite": summary.get("ui_suite"),
        "ui_checks": summary.get("ui_checks"),
        "data_interfaces": summary.get("data_interfaces"),
    }
