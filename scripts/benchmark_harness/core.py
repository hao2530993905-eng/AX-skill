from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import uuid
from pathlib import Path

GLOBAL_LOCK = Path.home() / ".benchmark-harness/active.lock"


class HarnessError(ValueError):
    pass


class LockError(HarnessError):
    pass


def require(condition, message):
    if not condition:
        raise HarnessError(message)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def uid(prefix):
    return f"{prefix}-{uuid.uuid4().hex}"


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def sha256(path):
    digest_obj = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest_obj.update(chunk)
    return digest_obj.hexdigest()


def tree_sha256(root):
    entries = []

    def scan_error(error):
        raise error

    for directory, dirs, files in os.walk(root, onerror=scan_error):
        for name in dirs + files:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                entries.append(f"l {relative} {os.readlink(path)}")
            elif path.is_dir():
                entries.append(f"d {relative}")
            else:
                entries.append(f"f {relative} {sha256(path)}")
    return hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()


def read_json(path):
    with Path(path).open(encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.pending")
    with temporary.open("xb") as handle:
        handle.write(encode(value) + b"\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def relative_file(root, relative):
    root = Path(root).resolve()
    require(isinstance(relative, str) and relative and not Path(relative).is_absolute(), "须使用包内相对路径")
    parts = Path(relative).parts
    require(".." not in parts and relative != ".", "文件引用越界")
    cursor = root
    for part in parts:
        cursor = cursor / part
        require(not cursor.is_symlink(), "引用含符号链接")
    path = root / relative
    require(path.resolve().is_relative_to(root), "文件引用越界")
    return path


@contextlib.contextmanager
def lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise LockError(f"已有活跃进程持有锁：{path}") from error
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Run:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.manifest = read_json(self.path / "run.json")
        require(
            isinstance(self.manifest, dict)
            and self.manifest.get("schema_version") == 2
            and self.manifest.get("format") == "metric-cases",
            "运行格式不兼容，需要 v2 metric-cases 运行目录",
        )
        self.last_hash = None
        with (self.path / "events.jsonl").open("rb") as handle:
            for line in handle:
                if not line.endswith(b"\n"):
                    break
                self.last_hash = json.loads(line).get("sha256")

    @classmethod
    def create(cls, root, candidate, *, candidate_source=None, mode="test", prefix="run"):
        root = Path(root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        run_id = uid(prefix)
        path = root / run_id
        path.mkdir(mode=0o700)
        identity = {**candidate, "delivered_at": now()}
        manifest = {
            "schema_version": 2,
            "format": "metric-cases",
            "run_id": run_id,
            "mode": mode,
            "created_at": now(),
            "ended_at": None,
            "state": "candidate_delivered",
            "candidate": identity,
            "metrics": "not_evaluated",
        }
        event_fields = {"identity": identity, "mode": mode}
        if candidate_source is not None:
            manifest["candidate_source"] = candidate_source
            event_fields["candidate_source"] = candidate_source
        write_json(path / "run.json", manifest)
        (path / "events.jsonl").touch(mode=0o600)
        run = cls(path)
        run.event("candidate_delivered", **event_fields)
        return run

    def save(self):
        write_json(self.path / "run.json", self.manifest)

    def artifact(self, data, suffix=".bin", category="test-evidence"):
        checksum = hashlib.sha256(data).hexdigest()
        relative = f"{category}/{checksum}{suffix}"
        path = self.path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        require(sha256(path) == checksum, "证据文件哈希冲突")
        return {"path": relative, "sha256": checksum, "bytes": len(data)}

    def event(self, kind, **fields):
        value = {
            "event_id": uid("event"),
            "recorded_at": now(),
            "kind": kind,
            **fields,
            "previous_sha256": self.last_hash,
        }
        value["sha256"] = digest(value)
        with (self.path / "events.jsonl").open("ab") as handle:
            handle.write(encode(value) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.last_hash = value["sha256"]
        return value

    def gap(self, code, **details):
        return self.event("capture_gap", code=code, **details)

    def recover_tail(self):
        path = self.path / "events.jsonl"
        complete = 0
        partial = b""
        with path.open("rb") as handle:
            for line in handle:
                if not line.endswith(b"\n"):
                    partial = line
                    break
                complete = handle.tell()
        if partial:
            artifact = self.artifact(partial, ".partial")
            with path.open("r+b") as handle:
                handle.truncate(complete)
                handle.flush()
                os.fsync(handle.fileno())
            self.gap("interrupted_event_write", bytes=len(partial), artifacts=[artifact])

    def events(self):
        with (self.path / "events.jsonl").open("rb") as handle:
            for line in handle:
                if not line.endswith(b"\n"):
                    break
                yield json.loads(line)


def inventory(root, exclude=(), exclude_names=(), exclude_prefixes=(), *, reject_symlinks=True):
    root = Path(root)
    excluded = set(exclude)
    excluded_names = set(exclude_names)
    prefixes = tuple(exclude_prefixes or ())
    files = {}
    for path in sorted(root.rglob("*")):
        rel_path = path.relative_to(root)
        relative = rel_path.as_posix()
        if relative in excluded or any(part in excluded_names for part in rel_path.parts):
            continue
        if any(relative == pref.rstrip("/") or relative.startswith(pref) for pref in prefixes):
            continue
        if path.is_symlink():
            if reject_symlinks:
                raise HarnessError(f"目录包含符号链接：{relative}")
            continue
        if path.is_file():
            files[relative] = sha256(path)
    return files


def inventory_diff(expected, actual):
    expected = dict(expected)
    actual = dict(actual)
    return {
        "extra": sorted(set(actual) - set(expected)),
        "missing": sorted(set(expected) - set(actual)),
        "changed": sorted(
            relative for relative in set(expected) & set(actual)
            if expected[relative] != actual[relative]
        ),
    }


def _safe_relative_file(root, relative):
    try:
        return relative_file(root, relative)
    except (HarnessError, OSError, TypeError, ValueError):
        return None


def _skip_lpips(_img_a, _img_b):
    return float("nan")


def _verify_ui_metrics_values(recorded, computed, *, strict_u2, check_degraded_u2_score=False):
    if not isinstance(recorded, dict) or not isinstance(computed, dict):
        return False
    if recorded.get("schema_version") != computed.get("schema_version"):
        return False
    rec_metrics = recorded.get("metrics")
    cmp_metrics = computed.get("metrics")
    if not isinstance(rec_metrics, dict) or not isinstance(cmp_metrics, dict):
        return False
    if rec_metrics.get("S1") != cmp_metrics.get("S1"):
        return False
    if rec_metrics.get("U1") != cmp_metrics.get("U1"):
        return False

    rec_formula = recorded.get("formula")
    cmp_formula = computed.get("formula")
    if not isinstance(rec_formula, dict) or not isinstance(cmp_formula, dict):
        return False
    for key in ("u2_formula_version", "u2_weights", "u2_normalization", "u2_pass_threshold"):
        if rec_formula.get(key) != cmp_formula.get(key):
            return False

    rec_cps = recorded.get("checkpoints")
    cmp_cps = computed.get("checkpoints")
    if not isinstance(rec_cps, list) or not isinstance(cmp_cps, list) or len(rec_cps) != len(cmp_cps):
        return False

    if strict_u2:
        return recorded == computed

    rec_u2 = rec_metrics.get("U2")
    cmp_u2 = cmp_metrics.get("U2")
    if not isinstance(rec_u2, dict) or not isinstance(cmp_u2, dict):
        return False
    for key in ("applicable_count", "not_applicable_count", "invalid_count"):
        if rec_u2.get(key) != cmp_u2.get(key):
            return False
    rec_sub_mean = rec_u2.get("submetrics_mean")
    cmp_sub_mean = cmp_u2.get("submetrics_mean")
    if not isinstance(rec_sub_mean, dict) or not isinstance(cmp_sub_mean, dict):
        return False
    for key in ("ssim", "psnr_db", "ssim_norm", "psnr_norm"):
        if rec_sub_mean.get(key) != cmp_sub_mean.get(key):
            return False
    if check_degraded_u2_score:
        for key in (
            "passed_count",
            "failed_count",
            "mean_score",
            "pass_rate",
            "status",
            "lpips_status",
            "degraded",
            "degraded_reason",
        ):
            if rec_u2.get(key) != cmp_u2.get(key):
                return False

    cp_keys = (
        ("id", "case_id", "metric", "label", "capture_status", "S1", "U1")
        if recorded.get("schema_version") == 2
        else ("id", "episode_id", "checkpoint_id", "selected_channels", "capture_status", "S1", "U1")
    )

    for r_cp, c_cp in zip(rec_cps, cmp_cps):
        if not isinstance(r_cp, dict) or not isinstance(c_cp, dict):
            return False
        for key in cp_keys:
            if r_cp.get(key) != c_cp.get(key):
                return False
        r_u2 = r_cp.get("U2")
        c_u2 = c_cp.get("U2")
        if not isinstance(r_u2, dict) or not isinstance(c_u2, dict):
            return False
        if r_u2.get("status") in {"not_applicable", "invalid"} or c_u2.get("status") in {"not_applicable", "invalid"}:
            if r_u2 != c_u2:
                return False
            continue
        for key in ("window_count_gold", "window_count_candidate", "window_count_penalty", "blank_candidate"):
            if r_u2.get(key) != c_u2.get(key):
                return False
        r_sub = r_u2.get("submetrics")
        c_sub = c_u2.get("submetrics")
        if not isinstance(r_sub, dict) or not isinstance(c_sub, dict):
            return False
        for key in ("ssim", "psnr_db", "ssim_norm", "psnr_norm"):
            if r_sub.get(key) != c_sub.get(key):
                return False
        r_pairs = r_u2.get("pairs")
        c_pairs = c_u2.get("pairs")
        if not isinstance(r_pairs, list) or not isinstance(c_pairs, list) or len(r_pairs) != len(c_pairs):
            return False
        for rp, cp_pair in zip(r_pairs, c_pairs):
            if not isinstance(rp, dict) or not isinstance(cp_pair, dict):
                return False
            for key in (
                "gold_image",
                "candidate_image",
                "gold_size",
                "candidate_size",
                "resized",
                "size_ratio",
                "blank_gold",
                "blank_candidate",
                "exact_match",
                "ssim",
                "ssim_norm",
                "psnr_db",
                "psnr_norm",
            ):
                if rp.get(key) != cp_pair.get(key):
                    return False
        if check_degraded_u2_score:
            for key in ("status", "score", "passed", "lpips_status", "degraded", "degraded_reason", "weights_used"):
                if r_u2.get(key) != c_u2.get(key):
                    return False
    return True


def _validate_capture_artifact_paths(
    run_root: Path,
    cap_id: str,
    cap: dict,
    *,
    owner_case_id: str | None,
    verified_case_artifacts: dict[str, dict[str, str]],
) -> list[dict]:
    """Ensure every candidate capture path resolves inside cases/<case_id>/ui/ and is hashed in case_executed."""
    path_errors: list[dict] = []

    def _check_path(raw_path, expected_sha=None):
        if not isinstance(raw_path, str) or not raw_path.strip():
            path_errors.append({"code": "ui_capture_path_invalid", "check_id": cap_id, "path": raw_path})
            return
        if Path(raw_path).is_absolute():
            path_errors.append({"code": "ui_capture_path_invalid", "check_id": cap_id, "path": raw_path})
            return
        resolved = _safe_relative_file(run_root, raw_path)
        if resolved is None or not resolved.is_file():
            path_errors.append({"code": "ui_capture_path_invalid", "check_id": cap_id, "path": raw_path})
            return
        rel = resolved.relative_to(run_root.resolve()).as_posix()
        parts = Path(rel).parts
        if len(parts) < 4 or parts[0] != "cases" or parts[2] != "ui":
            path_errors.append({"code": "ui_capture_path_invalid", "check_id": cap_id, "path": raw_path})
            return
        if owner_case_id is not None and parts[1] != owner_case_id:
            path_errors.append({"code": "ui_capture_path_invalid", "check_id": cap_id, "path": raw_path})
            return
        hashed_map = verified_case_artifacts.get(parts[1], {})
        if rel not in hashed_map:
            path_errors.append({"code": "ui_capture_artifact_unhashed", "check_id": cap_id, "path": rel})
            return
        if isinstance(expected_sha, str) and hashed_map[rel] != expected_sha:
            path_errors.append({"code": "artifact_hash_mismatch", "check_id": cap_id, "path": rel})

    def _check_ax_ref(ref):
        if ref is None:
            return
        if isinstance(ref, dict):
            if isinstance(ref.get("roots"), list):
                return
            if "path" in ref and ref["path"] is not None:
                _check_path(ref["path"], ref.get("sha256"))
        elif isinstance(ref, str):
            _check_path(ref)

    for key in ("ax", "final_ax", "before_ax"):
        _check_ax_ref(cap.get(key))
    for sample in cap.get("samples") or ():
        if isinstance(sample, dict):
            _check_ax_ref(sample.get("ax"))
    raw_imgs = cap.get("images") if cap.get("images") is not None else cap.get("screenshots")
    if isinstance(raw_imgs, (str, dict)):
        raw_imgs = [raw_imgs]
    for item in raw_imgs or ():
        if isinstance(item, dict) and item.get("path") is not None:
            _check_path(item["path"], item.get("sha256"))
        elif isinstance(item, str):
            _check_path(item)
    return path_errors


def _extract_command_pytest_args(command_doc: dict) -> list[str] | None:
    if not isinstance(command_doc, dict):
        return None
    cmd = command_doc.get("command")
    if isinstance(cmd, list) and "benchmark_harness.metric_plugin" in cmd:
        idx = cmd.index("benchmark_harness.metric_plugin") + 1
        if (
            idx + 1 < len(cmd)
            and cmd[idx] == "-p"
            and isinstance(cmd[idx + 1], str)
            and (cmd[idx + 1] == "pytest_check" or cmd[idx + 1].startswith("pytest_check."))
        ):
            idx += 2
        if idx < len(cmd):
            return [str(tok) for tok in cmd[idx + 1:]]
        return []
    raw_args = command_doc.get("pytest_args")
    if isinstance(raw_args, list) and all(isinstance(arg, str) for arg in raw_args):
        return raw_args
    return None


def verify_run(run):
    errors = []
    count = 0
    previous = None
    candidate_events = []
    run_started_events = []
    gold_events = []
    case_events = {}
    verified_case_artifacts = {}
    latest_summary = None
    latest_ui_suite_summary = None
    latest_ui_summary = None

    path = run.path / "events.jsonl"
    with path.open("rb") as handle:
        if path.stat().st_size:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                errors.append({"code": "incomplete_event_tail"})

    try:
        for event in run.events():
            count += 1
            if event.get("previous_sha256") != previous or event.get("sha256") != digest(
                {key: value for key, value in event.items() if key != "sha256"}
            ):
                errors.append({"event_id": event.get("event_id"), "code": "event_hash_chain_mismatch"})
            previous = event.get("sha256")
            kind = event.get("kind")
            if kind == "candidate_delivered":
                candidate_events.append(event)
            elif kind == "run_started":
                run_started_events.append(event)
            elif kind == "gold_snapshotted":
                gold_events.append(event)
            elif kind == "case_executed":
                cid = event.get("case_id")
                if isinstance(cid, str) and cid:
                    case_events[cid] = event
            elif kind == "business_summary":
                latest_summary = event
            elif kind == "ui_suite_summary":
                latest_ui_suite_summary = event
            elif kind == "ui_metrics_summary":
                latest_ui_summary = event

            event_verified_artifacts = {}
            for artifact in event.get("artifacts", []):
                if not isinstance(artifact, dict) or not isinstance(artifact.get("path"), str):
                    errors.append({"event_id": event.get("event_id"), "code": "invalid_artifact_entry"})
                    continue
                artifact_path = _safe_relative_file(run.path, artifact["path"])
                if artifact_path is None or not artifact_path.is_file() or sha256(artifact_path) != artifact.get("sha256"):
                    errors.append({"event_id": event.get("event_id"), "code": "artifact_hash_mismatch", "path": artifact["path"]})
                else:
                    rel_norm = artifact_path.relative_to(run.path).as_posix()
                    event_verified_artifacts[rel_norm] = artifact.get("sha256")
            if kind == "case_executed":
                cid = event.get("case_id")
                if isinstance(cid, str) and cid:
                    verified_case_artifacts[cid] = event_verified_artifacts
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, KeyError, TypeError) as error:
        errors.append({"code": "corrupt_event_log", "error": str(error)})

    if len(candidate_events) != 1 or candidate_events[0].get("identity") != run.manifest.get("candidate"):
        errors.append({"code": "candidate_manifest_changed"})
    elif ("candidate_source" in candidate_events[0] or "candidate_source" in run.manifest) and (
        candidate_events[0].get("candidate_source") != run.manifest.get("candidate_source")
    ):
        errors.append({"code": "candidate_manifest_changed"})
    elif ("mode" in candidate_events[0] or "mode" in run.manifest) and (
        candidate_events[0].get("mode") != run.manifest.get("mode")
    ):
        errors.append({"code": "run_metadata_manifest_mismatch", "field": "mode"})

    valid_run_states = {"candidate_delivered", "testing", "testing_interrupted", "tested"}
    run_state = run.manifest.get("state")
    if run_state not in valid_run_states:
        errors.append({"code": "run_state_invalid", "state": run_state})
    if run_state in {"testing", "testing_interrupted", "tested"} and len(run_started_events) != 1:
        errors.append({"code": "run_started_missing" if not run_started_events else "run_started_duplicate"})
    elif len(run_started_events) > 1:
        errors.append({"code": "run_started_duplicate"})

    run_started = run_started_events[0] if len(run_started_events) == 1 else None
    run_state_invalid_recorded = run_state not in valid_run_states
    metrics_mismatch_recorded = False
    if run_state == "candidate_delivered":
        if (
            run_started is not None
            or latest_ui_summary is not None
            or latest_ui_suite_summary is not None
        ):
            errors.append({"code": "run_state_invalid", "state": run_state})
            run_state_invalid_recorded = True
        elif latest_summary is not None and (
            len(case_events) > 0
            or (
                isinstance(latest_summary.get("business"), dict)
                and latest_summary["business"].get("total", 0) > 0
            )
        ):
            errors.append({"code": "run_state_invalid", "state": run_state})
            run_state_invalid_recorded = True
        if run.manifest.get("metrics") != "not_evaluated":
            errors.append({"code": "run_metrics_status_mismatch"})
            metrics_mismatch_recorded = True
    anchored_fields = (
        "mode",
        "candidate_relation",
        "selected_metrics",
        "selected_cases",
        "inspect_draft",
        "allow_validated",
        "tests_root",
        "tests_root_sha256",
        "pytest_args",
    )
    if run_started is not None:
        if run_started.get("tests_root_present") != (run_started.get("tests_root") is not None):
            errors.append({"code": "run_metadata_manifest_mismatch", "field": "tests_root_present"})
        if "pytest_args" in run_started:
            raw_pa = run_started.get("pytest_args")
            if not isinstance(raw_pa, list) or not all(isinstance(arg, str) for arg in raw_pa):
                errors.append({"code": "run_metadata_manifest_mismatch", "field": "pytest_args"})
        for field in anchored_fields:
            if run_started.get(field) != run.manifest.get(field):
                errors.append({"code": "run_metadata_manifest_mismatch", "field": field})

    results_path = run.path / "harness_run.json"
    results_required = (
        latest_summary is not None
        or latest_ui_suite_summary is not None
        or latest_ui_summary is not None
        or run_state in {"testing", "testing_interrupted", "tested"}
    )
    if results_required and not results_path.is_file():
        errors.append({"code": "run_results_missing", "path": results_path.name})

    results = None
    if results_path.is_file():
        try:
            results = read_json(results_path)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
            errors.append({"code": "corrupt_run_results", "path": results_path.name, "error": str(error)})

    if isinstance(results, dict):
        if run_state == "candidate_delivered" and len(case_events) > 0 and not run_state_invalid_recorded:
            errors.append({"code": "run_state_invalid", "state": run_state})
            run_state_invalid_recorded = True
        if results.get("schema_version") != 2 or results.get("format") != "metric-cases":
            errors.append({"code": "run_results_format_invalid"})
        if results.get("candidate") != run.manifest.get("candidate"):
            errors.append({"code": "candidate_result_changed"})
        elif ("candidate_source" in results or "candidate_source" in run.manifest) and (
            results.get("candidate_source") != run.manifest.get("candidate_source")
        ):
            errors.append({"code": "candidate_result_changed"})

        if run_started is not None:
            for field in anchored_fields:
                if results.get(field) != run_started.get(field):
                    errors.append({"code": "run_metadata_result_mismatch", "field": field})
        else:
            for field in anchored_fields:
                if field in results and field in run.manifest and results.get(field) != run.manifest.get(field):
                    errors.append({"code": "run_metadata_result_mismatch", "field": field})

        gold_files = results.get("gold_files")
        if "gold_files" in results and not isinstance(gold_files, dict):
            errors.append({"code": "gold_files_invalid"})
            gold_files = {}
        for relative, expected in (gold_files or {}).items():
            file_path = _safe_relative_file(run.path / "gold", relative)
            if file_path is None or not file_path.is_file() or sha256(file_path) != expected:
                errors.append({"code": "gold_snapshot_changed", "path": relative})

        manifest_path = run.path / "gold/manifest.json"
        gold_manifest = None
        expected_manifest_sha = (
            results.get("gold", {}).get("manifest_sha256")
            if isinstance(results.get("gold"), dict)
            else None
        )
        if not manifest_path.is_file() or sha256(manifest_path) != expected_manifest_sha:
            errors.append({"code": "gold_manifest_changed"})
        else:
            try:
                gold_manifest = read_json(manifest_path)
            except (json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
                errors.append({"code": "gold_manifest_corrupt", "error": str(error)})

        if gold_events and expected_manifest_sha and gold_events[-1].get("manifest_sha256") != expected_manifest_sha:
            errors.append({"code": "gold_event_manifest_mismatch"})
        if (
            run_started is not None
            and run_started.get("gold_manifest_sha256") is not None
            and expected_manifest_sha is not None
            and run_started.get("gold_manifest_sha256") != expected_manifest_sha
        ):
            errors.append({"code": "gold_event_manifest_mismatch"})

        if isinstance(gold_manifest, dict):
            cand_sha = (run.manifest.get("candidate") or {}).get("app_sha256")
            expected_relation = {
                key: bool(
                    cand_sha
                    and isinstance(gold_manifest.get(key), dict)
                    and gold_manifest[key].get("app_sha256") == cand_sha
                )
                for key in ("original_a", "reference_b")
            }
            if (
                run.manifest.get("candidate_relation") is not None
                and run.manifest.get("candidate_relation") != expected_relation
            ) or (
                results.get("candidate_relation") is not None
                and results.get("candidate_relation") != expected_relation
            ):
                errors.append({"code": "candidate_relation_mismatch"})

        if isinstance(gold_manifest, dict) and isinstance(gold_manifest.get("files"), dict):
            if "gold_files" in results and gold_files != gold_manifest["files"]:
                errors.append({"code": "gold_files_mismatch"})
            try:
                from .metric_gold import package_files
                actual_gold = package_files(run.path / "gold")
                diff = inventory_diff(gold_manifest["files"], actual_gold)
                if any(diff.values()):
                    errors.append({"code": "gold_snapshot_changed", "diff": diff})
            except (HarnessError, OSError) as error:
                errors.append({"code": "gold_snapshot_changed", "error": str(error)})

        case_results = results.get("results")
        expected_ui_captures = {}
        capture_owner_case = {}
        if not isinstance(case_results, list):
            errors.append({"code": "case_results_invalid"})
            case_results = []
        else:
            seen_ids = set()
            for item in case_results:
                if not isinstance(item, dict) or not isinstance(item.get("case_id"), str):
                    errors.append({"code": "case_result_entry_invalid"})
                    continue
                cid = item["case_id"]
                seen_ids.add(cid)
                ev = case_events.get(cid)
                if ev is None:
                    errors.append({"code": "case_event_missing", "case_id": cid})
                else:
                    if (
                        ev.get("metric") != item.get("metric")
                        or ev.get("status") != item.get("status")
                        or ev.get("pytest_exit_code") != item.get("pytest_exit_code")
                        or ev.get("execution_errors", []) != item.get("execution_errors", [])
                    ):
                        errors.append({"code": "case_result_event_mismatch", "case_id": cid})

                    result_rel = f"cases/{cid}/result.json"
                    if result_rel not in verified_case_artifacts.get(cid, {}):
                        errors.append({"code": "case_result_artifact_missing", "case_id": cid, "path": result_rel})
                    else:
                        disk_result_path = _safe_relative_file(run.path, result_rel)
                        if disk_result_path is None or not disk_result_path.is_file():
                            errors.append({"code": "case_result_file_mismatch", "case_id": cid})
                        else:
                            try:
                                disk_record = read_json(disk_result_path)
                                if disk_record != item:
                                    errors.append({"code": "case_result_file_mismatch", "case_id": cid})
                            except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                                errors.append({"code": "case_result_file_mismatch", "case_id": cid})

                    if (
                        run_started is not None
                        and "pytest_args" in run_started
                        and isinstance(run_started.get("pytest_args"), list)
                    ):
                        expected_pytest_args = run_started["pytest_args"]
                        cmd_rel = f"cases/{cid}/command.json"
                        if cmd_rel in verified_case_artifacts.get(cid, {}):
                            disk_cmd_path = _safe_relative_file(run.path, cmd_rel)
                            if disk_cmd_path is not None and disk_cmd_path.is_file():
                                try:
                                    command_doc = read_json(disk_cmd_path)
                                    actual_cmd_args = _extract_command_pytest_args(command_doc)
                                    recorded_cmd_args = (
                                        command_doc.get("pytest_args")
                                        if isinstance(command_doc, dict) and "pytest_args" in command_doc
                                        else None
                                    )
                                    if (
                                        (actual_cmd_args is not None and actual_cmd_args != expected_pytest_args)
                                        or (
                                            recorded_cmd_args is not None
                                            and recorded_cmd_args != expected_pytest_args
                                        )
                                    ):
                                        errors.append(
                                            {"code": "case_command_pytest_args_mismatch", "case_id": cid}
                                        )
                                except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                                    errors.append(
                                        {"code": "case_command_pytest_args_mismatch", "case_id": cid}
                                    )

                item_caps = item.get("ui_captures")
                if isinstance(item_caps, dict):
                    for cap_id, cap_val in item_caps.items():
                        cap_key = str(cap_id)
                        expected_ui_captures[cap_key] = cap_val
                        capture_owner_case[cap_key] = cid
                        if isinstance(cap_val, dict):
                            errors.extend(
                                _validate_capture_artifact_paths(
                                    run.path,
                                    cap_key,
                                    cap_val,
                                    owner_case_id=cid,
                                    verified_case_artifacts=verified_case_artifacts,
                                )
                            )
            if (
                run_state == "tested"
                or latest_summary is not None
                or latest_ui_suite_summary is not None
            ) and set(case_events) != seen_ids:
                errors.append({"code": "case_events_set_mismatch"})

        if "ui_captures" in results:
            top_caps = results.get("ui_captures")
            if not isinstance(top_caps, dict):
                errors.append({"code": "ui_captures_mismatch"})
            else:
                if top_caps != expected_ui_captures:
                    errors.append({"code": "ui_captures_mismatch"})
                for cap_id, cap_val in top_caps.items():
                    if isinstance(cap_val, dict):
                        cap_key = str(cap_id)
                        if cap_key not in capture_owner_case:
                            errors.extend(
                                _validate_capture_artifact_paths(
                                    run.path,
                                    cap_key,
                                    cap_val,
                                    owner_case_id=None,
                                    verified_case_artifacts=verified_case_artifacts,
                                )
                            )

        computed_business = None
        computed_ui_suite = None
        computed_overall = None
        try:
            from .metric_runner import (
                overall_execution_status,
                summarize_business_results,
                summarize_ui_suite_results,
            )
            computed_business = summarize_business_results(case_results)
            computed_ui_suite = summarize_ui_suite_results(case_results)
            computed_overall = overall_execution_status(computed_business, computed_ui_suite)
        except (HarnessError, json.JSONDecodeError, OSError, KeyError, TypeError, ValueError) as error:
            errors.append({"code": "business_summary_changed", "error": str(error)})

        if computed_business is not None:
            if "business" in results:
                if (
                    results.get("business") != computed_business
                    or results.get("metrics") != computed_business["metrics"]
                    or latest_summary is None
                    or latest_summary.get("business") != computed_business
                    or latest_summary.get("selected_metrics") != results.get("selected_metrics")
                    or latest_summary.get("selected_cases") != results.get("selected_cases")
                ):
                    errors.append({"code": "business_summary_changed"})
            elif run_state == "tested" or latest_summary is not None:
                errors.append({"code": "business_summary_changed", "reason": "business_summary_missing"})

            if computed_ui_suite is not None:
                if (
                    results.get("ui_suite") != computed_ui_suite
                    or latest_ui_suite_summary is None
                    or latest_ui_suite_summary.get("ui_suite") != computed_ui_suite
                    or latest_ui_suite_summary.get("selected_metrics") != results.get("selected_metrics")
                    or latest_ui_suite_summary.get("selected_cases") != results.get("selected_cases")
                ):
                    errors.append({"code": "ui_suite_summary_changed"})
                if results.get("overall_status") != computed_overall:
                    errors.append({"code": "overall_status_mismatch"})
            else:
                if results.get("ui_suite") is not None or latest_ui_suite_summary is not None:
                    errors.append({"code": "ui_suite_summary_changed"})
                if "overall_status" in results and results.get("overall_status") != computed_overall:
                    errors.append({"code": "overall_status_mismatch"})

            if latest_summary is not None or latest_ui_suite_summary is not None or run_state == "tested":
                recorded_metrics = run.manifest.get("metrics")
                if run_state == "testing_interrupted":
                    if (
                        recorded_metrics not in {computed_overall, "not_evaluated"}
                        and not metrics_mismatch_recorded
                    ):
                        errors.append({"code": "run_metrics_status_mismatch"})
                        metrics_mismatch_recorded = True
                elif recorded_metrics != computed_overall and not metrics_mismatch_recorded:
                    errors.append({"code": "run_metrics_status_mismatch"})
                    metrics_mismatch_recorded = True

        ui_checks_path = run.path / "gold/ui_checks.json"
        recorded_ui = results.get("ui_metrics")
        if recorded_ui is not None:
            try:
                from .ui_scoring import lpips_availability, summarize_v2_ui_metrics
                require(isinstance(recorded_ui, dict), "ui_metrics 须为对象")
                json.dumps(recorded_ui, allow_nan=False)
                ui_checks_doc = read_json(ui_checks_path)
                ui_sha = digest(recorded_ui)
                if (
                    latest_ui_summary is None
                    or latest_ui_summary.get("ui_metrics_sha256") != ui_sha
                    or latest_ui_summary.get("schema_version") != recorded_ui.get("schema_version")
                    or latest_ui_summary.get("formula") != recorded_ui.get("formula")
                    or latest_ui_summary.get("metrics") != recorded_ui.get("metrics")
                    or latest_ui_summary.get("checkpoint_count") != len(recorded_ui.get("checkpoints") or [])
                    or latest_ui_summary.get("selected_metrics") != results.get("selected_metrics")
                    or latest_ui_summary.get("selected_cases") != results.get("selected_cases")
                ):
                    errors.append({"code": "ui_metrics_summary_changed"})

                gold_catalogs = {}
                if isinstance(gold_manifest, dict) and isinstance(gold_manifest.get("metrics"), dict):
                    for metric_name in gold_manifest["metrics"]:
                        cat_path = _safe_relative_file(run.path / "gold", f"metrics/{metric_name}.json")
                        if cat_path is not None and cat_path.is_file():
                            try:
                                cat_doc = read_json(cat_path)
                                if isinstance(cat_doc, dict):
                                    gold_catalogs[metric_name] = cat_doc
                            except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                                pass

                gold_input = {
                    "root": run.path / "gold",
                    "manifest": gold_manifest or {},
                    "ui_checks": ui_checks_doc,
                    "catalogs": gold_catalogs,
                }
                rec_u2_lpips = (recorded_ui.get("metrics") or {}).get("U2", {}).get("lpips_status")
                avail = bool(lpips_availability().get("available"))
                if rec_u2_lpips == "not_applicable" or (rec_u2_lpips == "lpips_missing" and not avail):
                    computed_ui = summarize_v2_ui_metrics(gold_input, results, artifacts_dir=run.path)
                    ui_ok = _verify_ui_metrics_values(recorded_ui, computed_ui, strict_u2=True)
                elif rec_u2_lpips == "computed" and avail:
                    computed_ui = summarize_v2_ui_metrics(gold_input, results, artifacts_dir=run.path)
                    cmp_lpips = (computed_ui.get("metrics") or {}).get("U2", {}).get("lpips_status")
                    if cmp_lpips == "computed":
                        ui_ok = _verify_ui_metrics_values(recorded_ui, computed_ui, strict_u2=True)
                    else:
                        ui_ok = _verify_ui_metrics_values(
                            recorded_ui, computed_ui, strict_u2=False, check_degraded_u2_score=False
                        )
                elif rec_u2_lpips == "computed" and not avail:
                    computed_ui = summarize_v2_ui_metrics(gold_input, results, artifacts_dir=run.path)
                    ui_ok = _verify_ui_metrics_values(
                        recorded_ui, computed_ui, strict_u2=False, check_degraded_u2_score=False
                    )
                elif rec_u2_lpips == "lpips_missing" and avail:
                    computed_ui = summarize_v2_ui_metrics(
                        gold_input, results, artifacts_dir=run.path, lpips_fn=_skip_lpips
                    )
                    ui_ok = _verify_ui_metrics_values(
                        recorded_ui, computed_ui, strict_u2=False, check_degraded_u2_score=True
                    )
                else:
                    ui_ok = False
                if not ui_ok:
                    errors.append({"code": "ui_metrics_changed"})
            except (HarnessError, json.JSONDecodeError, OSError, KeyError, TypeError, ValueError) as error:
                errors.append({"code": "ui_metrics_changed", "error": str(error)})
        elif latest_ui_summary is not None or (
            (
                run_state == "tested"
                or (
                    run_started is not None
                    and (latest_summary is not None or latest_ui_suite_summary is not None)
                    and run_state != "testing_interrupted"
                )
            )
            and ui_checks_path.is_file()
        ):
            errors.append({"code": "ui_metrics_summary_changed", "reason": "ui_metrics_missing"})

    return {
        "run_id": run.manifest["run_id"],
        "events": count,
        "cases": len(case_events),
        "integrity": "ok" if not errors else "error",
        "errors": errors,
    }
