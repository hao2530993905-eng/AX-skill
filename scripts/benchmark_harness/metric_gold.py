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
DEFAULT_MINIMUMS = {"F1": 100, "F2": 40, "D1": 40, "D3": 40, "D4": 40}
MINIMUMS = DEFAULT_MINIMUMS
METRIC_NAMES = ("F1", "F2", "D1", "D3", "D4")
STATUSES = ("passed", "failed", "blocked", "invalid", "skipped", "not_evaluated")

_SUITE_EXCLUDE_NAMES = frozenset({".DS_Store", "__pycache__", ".pytest_cache"})
_PACKAGE_EXCLUDE_NAMES = frozenset({".DS_Store", ".gold.lock", "__pycache__", ".pytest_cache"})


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


def validate_minimums(minimums, minimums_reason=None):
    require(
        isinstance(minimums, dict) and set(minimums) == set(METRIC_NAMES),
        "minimums 须精确包含 F1/F2/D1/D3/D4 五个指标键",
    )
    for metric in METRIC_NAMES:
        val = minimums[metric]
        require(type(val) is int and val >= 1, f"minimums[{metric}] 须为正整数")
    cleaned = {metric: minimums[metric] for metric in METRIC_NAMES}
    if cleaned != DEFAULT_MINIMUMS:
        require(
            isinstance(minimums_reason, str) and bool(minimums_reason.strip()),
            "自定义指标最低数量（偏离默认 100/40/40/40/40）须提供非空 minimums_reason",
        )
    elif minimums_reason is not None:
        require(isinstance(minimums_reason, str), "minimums_reason 须为字符串或 null")
    return cleaned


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
    eff_minimums = dict(DEFAULT_MINIMUMS) if minimums is None else validate_minimums(
        minimums,
        "custom" if minimums != DEFAULT_MINIMUMS else None,
    )
    ids, semantic, tests = {}, {}, {}
    for metric, catalog in catalogs.items():
        require(metric in METRIC_NAMES and catalog.get("metric") == metric, "未知指标或指标文件错位")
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
    shortages = {
        m: max(0, eff_minimums[m] - len(catalogs.get(m, {}).get("cases", [])))
        for m in METRIC_NAMES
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


def validate_test_node(base, test):
    file, *nodes = test.split("::")
    require(bool(nodes), f"pytest 节点无效：{test}")
    path = relative_file(base, file)
    require(path.is_file(), f"测试文件不存在：{file}")
    body = ast.parse(path.read_text(encoding="utf-8"), filename=str(path)).body
    match = None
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
        body = match.body
    require(isinstance(match, (ast.FunctionDef, ast.AsyncFunctionDef)), f"test 必须定位到函数：{test}")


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


def _has_frozen_metrics(manifest: dict | None) -> bool:
    if not isinstance(manifest, dict):
        return False
    metrics = manifest.get("metrics")
    return isinstance(metrics, dict) and any(
        isinstance(meta, dict) and meta.get("status") == "frozen"
        for meta in metrics.values()
    )


def _has_ever_frozen_metrics(manifest: dict | None) -> bool:
    if not isinstance(manifest, dict):
        return False
    metrics = manifest.get("metrics")
    return isinstance(metrics, dict) and any(
        isinstance(meta, dict)
        and (meta.get("status") == "frozen" or bool(_metric_frozen_versions(meta)))
        for meta in metrics.values()
    )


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
    return metric if metric in METRIC_NAMES else None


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
    manifest.setdefault("role_equivalence", copy.deepcopy(ROLE_GROUPS))
    manifest.setdefault("normalization", {"dynamic_text": [], "ignore_identifiers": []})
    manifest.setdefault("brand_tokens", [])
    manifest.setdefault("reference_b", None)
    manifest.setdefault("original_a", None)
    manifest.setdefault("project_binding", None)

    metrics_map = manifest.get("metrics", {})
    states = [metrics_map[m]["status"] for m in METRIC_NAMES if m in metrics_map]
    manifest["status"] = (
        "frozen"
        if len(states) == len(METRIC_NAMES) and all(s == "frozen" for s in states)
        else "validated"
        if len(states) == len(METRIC_NAMES) and all(s in {"validated", "frozen"} for s in states)
        else "draft"
    )
    manifest["ui_checks"] = _ui_checks_manifest_entry(directory)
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
        self.minimums = validate_minimums(manifest.get("minimums"), manifest.get("minimums_reason"))
        self.minimums_reason = _clean_reason(manifest.get("minimums_reason"))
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

        self.catalogs = {}
        for metric, meta in manifest.get("metrics", {}).items():
            require(metric in METRIC_NAMES, f"未知指标：{metric}")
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
                require(
                    len(catalog["cases"]) >= self.minimums[metric],
                    f"{metric} 已冻结但用例数不足最低要求（至少需要 {self.minimums[metric]} 个不重复用例）",
                )
            self.catalogs[metric] = catalog
            for case in catalog["cases"]:
                validate_test_node(self.path, case["test"])

        validate_catalogs(self.catalogs, minimums=self.minimums)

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

        self.hash = sha256(self.path / "manifest.json")
        self.metric_mode = True
        self.values = {f"metrics/{m}.json": c for m, c in self.catalogs.items()}
        if self.ui_checks is not None:
            self.values["ui_checks.json"] = self.ui_checks

        if formal:
            self.require_formal(allow_validated=allow_validated)

    def require_formal(self, metrics=None, *, allow_validated=False):
        if metrics is None:
            selected = list(METRIC_NAMES)
        else:
            selected = list(dict.fromkeys(metrics))
            require(selected, "正式评测至少需要指定一个指标")
            unknown = [m for m in selected if m not in METRIC_NAMES]
            require(not unknown, f"未知指标：{', '.join(unknown)}")
        missing = [m for m in selected if m not in self.catalogs]
        require(not missing, f"正式评测所需指标尚未生成：{', '.join(missing)}")
        allowed_states = {"validated", "frozen"} if allow_validated else {"frozen"}
        for metric in selected:
            minimum = self.minimums[metric]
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
            "shortages": shortages,
            "reference_b": copy.deepcopy(self.manifest.get("reference_b")),
            "original_a": copy.deepcopy(self.manifest.get("original_a")),
            "project_binding": copy.deepcopy(self.manifest.get("project_binding")),
            "ui_checks": copy.deepcopy(self.manifest.get("ui_checks")),
            "metrics": {
                m: {
                    "version": self.manifest.get("metrics", {}).get(m, {}).get("version"),
                    "count": len(self.catalogs.get(m, {}).get("cases", [])),
                    "minimum": self.minimums[m],
                    "missing": shortages[m],
                    "status": self.manifest.get("metrics", {}).get(m, {}).get("status", "not_generated"),
                }
                for m in METRIC_NAMES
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
        for item_name in ("manifest.json", "ui_checks.json"):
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
        for rel in ("validation", "evidence", "ui_checks.json"):
            target = directory / rel
            if target.exists():
                backup_target = backup_dir / rel
                shutil.move(str(target), str(backup_target))
                moved.append((target, backup_target))
        seal(directory, manifest)
        refreshed = MetricGold(directory)
    except Exception:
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
    require(metric in METRIC_NAMES, f"未知指标：{metric}")
    require(isinstance(document, dict), "document 须为 JSON 对象")
    project = Path(project).expanduser().resolve()
    directory = project / "benchmark_gold"
    existing = MetricGold(directory) if (directory / "manifest.json").exists() else None

    if existing:
        current_minimums = dict(existing.minimums)
        current_reason = existing.minimums_reason
        if "minimums" in document or "minimums_reason" in document:
            new_minimums = document.get("minimums", current_minimums)
            new_reason = document.get("minimums_reason", current_reason)
            validated_minimums = validate_minimums(new_minimums, new_reason)
            validated_reason = _clean_reason(new_reason)
            if validated_minimums != current_minimums or validated_reason != current_reason:
                require(
                    not _has_ever_frozen_metrics(existing.manifest),
                    "存在已冻结或历史已冻结指标时不能修改 minimums 配置",
                )
        else:
            validated_minimums = current_minimums
            validated_reason = current_reason
        manifest = copy.deepcopy(existing.manifest)
        manifest["minimums"] = validated_minimums
        manifest["minimums_reason"] = validated_reason
    else:
        raw_minimums = document.get("minimums", dict(DEFAULT_MINIMUMS))
        raw_reason = document.get("minimums_reason")
        validated_minimums = validate_minimums(raw_minimums, raw_reason)
        validated_reason = _clean_reason(raw_reason)
        default_gold_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", project.name).strip("_.-") or "APP_GOLD"
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "format": FORMAT,
            "gold_id": document.get("gold_id", default_gold_id),
            "version": document.get("version", DEFAULT_VERSION),
            "minimums": validated_minimums,
            "minimums_reason": validated_reason,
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
            validate_test_node(stage, case["test"])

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
        evidence_dir = directory / "evidence" / metric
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
        require(metric_scope in METRIC_NAMES, f"未知 metric_scope：{metric_scope}")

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
                require(metric in METRIC_NAMES, f"UI 检查点 {cid} metric 无效：{metric}")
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
                        not (c.get("metric") == metric_scope and c.get("source") == "auto_capture")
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
                    or (c.get("metric") != metric_scope and c["id"] not in seen_new_ids)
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


def freeze(project, metric=None) -> dict:
    path = Path(project).expanduser().resolve() / "benchmark_gold"
    gold = MetricGold(path)
    selected = [metric] if metric else list(METRIC_NAMES)
    for name in selected:
        require(name in METRIC_NAMES, f"未知指标：{name}")
        require(name in gold.catalogs, f"尚未生成指标：{name}")
        minimum = gold.minimums[name]
        require(
            len(gold.catalogs[name]["cases"]) >= minimum,
            f"{name} 至少需要 {minimum} 个不重复用例",
        )
        require(
            gold.manifest["metrics"][name]["status"] in {"validated", "frozen"},
            f"{name} 尚未完成当前版本的验证",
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


def export(project, destination) -> dict:
    path = Path(project).expanduser().resolve() / "benchmark_gold"
    gold = MetricGold(path, formal=True)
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
        "ui_checks": summary.get("ui_checks"),
    }
