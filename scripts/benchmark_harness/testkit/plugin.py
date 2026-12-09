"""
Pytest plugin for Candidate C blackbox macOS testing (v2 metric-cases + S1/U1/U2).

Activate explicitly with:
    pytest -p benchmark_harness.testkit.plugin ...

Provides:
  - Marker: `@pytest.mark.gold(...)`
  - Causal outcome helpers: `mark_blocked(...)` and `mark_invalid(...)`
  - Five-state JSON ledger (`passed` / `failed` / `blocked` / `invalid` / `skipped`)
    with per-metric (`F1`/`F2`/`D1`/`D3`/`D4` and `S1`/`U1`/`U2`) aggregation.
  - Gold-linked fixtures: `gold_dir`, `gold_context`, `launch_app`,
    `capture_ui_checkpoint`, `record_ui_result`, `dump_ax_snapshot`
  - Safe isolated runtime fixtures: `app_path`, `fresh_work_dir`, `app_process`,
    `app_window`, `ax`, `ax_for`, `check_app_alive`, `check_ax_permission`,
    `official_screenshots_dir`, `recreated_screenshots_dir`.

Safety guarantees:
  - Never runs unscoped `pgrep` or kills unrelated apps/system processes.
  - Never deletes host `~/Library` preferences, Saved Application State, or
    `~/Library/Autosave Information`.
  - Never aborts the pytest session on missing AX permission (only marks the
    AX-dependent test invalid so pure data checks continue running).
  - Launches and terminates only the specific isolated instance started for each test.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from ..core import HarnessError, read_json, sha256, write_json
from ..macos import build, canonical_app_path
from ..metric_gold import identifier
from ..rules import expand_work_templates
from ..ui_scoring import UI_METRIC_NAMES
from . import verifier_helpers as helpers
from .gold_bridge import GoldContext, summarize_blackbox_results

_SESSION_RECORDS: dict[str, dict] = {}
_PID_REGISTRY_PATHS: dict[int, Path] = {}


# ── Causal outcome helpers (five-state accounting) ──────────────────────────

class BlackboxBlocked(pytest.fail.Exception):
    """Raised by `mark_blocked()` to mark a test as blocked (not a direct failure)."""

    def __init__(self, reason: str, *, cause: str | None = None, failure_type: str = "cascade"):
        self.reason = str(reason)
        self.cause = str(cause) if cause is not None else None
        self.failure_type = str(failure_type or "cascade")
        detail = f"[BLOCKED/{self.failure_type}] {self.reason}"
        if self.cause:
            detail += f" (cause={self.cause})"
        super().__init__(detail, pytrace=False)


class BlackboxInvalid(pytest.fail.Exception):
    """Raised by `mark_invalid()` to mark a test as invalid (environment/precondition invalid)."""

    def __init__(self, reason: str):
        self.reason = str(reason)
        super().__init__(f"[INVALID] {self.reason}", pytrace=False)


def mark_blocked(reason: str, *, cause: str | None = None, failure_type: str = "cascade"):
    """Stop the current test and record it as `blocked` (default `failure_type="cascade"`)."""
    raise BlackboxBlocked(reason, cause=cause, failure_type=failure_type)


def mark_invalid(reason: str):
    """Stop the current test and record it as `invalid` (without aborting the pytest session)."""
    raise BlackboxInvalid(reason)


# ── Pytest hooks: markers & five-state ledger ───────────────────────────────

def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "gold(case_id, metric, unit_id, metrics): "
        "bind blackbox test to a v2 Gold metric case",
    )


def pytest_sessionstart(session):
    _SESSION_RECORDS.clear()
    _PID_REGISTRY_PATHS.clear()


def _results_output_path() -> str:
    return os.environ.get("BLACKBOX_RESULTS_FILE") or ""


def _normalize_str_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        item = value.strip()
        return [item] if item else []
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if isinstance(v, str) and v.strip()]
    return []


def _extract_ui_results(item) -> dict:
    grouped: dict[str, list[dict]] = {}

    def _add(metric_raw, payload):
        metric = str(metric_raw).strip().upper()
        if metric in UI_METRIC_NAMES and isinstance(payload, dict):
            grouped.setdefault(metric, []).append(payload)

    for key, value in getattr(item, "user_properties", ()) or ():
        if key == "ui_result" and isinstance(value, dict):
            _add(value.get("metric", ""), value.get("result"))
        elif key == "ui_results":
            if isinstance(value, dict):
                for m_key, m_val in value.items():
                    if isinstance(m_val, dict):
                        _add(m_key, m_val)
                    elif isinstance(m_val, list):
                        for entry in m_val:
                            _add(m_key, entry)
            elif isinstance(value, list):
                for entry in value:
                    if isinstance(entry, dict):
                        _add(
                            entry.get("metric", ""),
                            entry.get("result") if isinstance(entry.get("result"), dict) else entry,
                        )
        elif isinstance(key, str) and key.strip().upper() in UI_METRIC_NAMES and isinstance(value, dict):
            _add(key, value)
    return {
        metric: entries[0] if len(entries) == 1 else entries
        for metric, entries in grouped.items()
    }


def _extract_gold_meta(item) -> dict | None:
    marker = item.get_closest_marker("gold")
    if marker is None:
        return None
    metrics = _normalize_str_list(marker.kwargs.get("metrics") or marker.kwargs.get("metric"))
    return {
        "case_id": marker.kwargs.get("case_id") or marker.kwargs.get("unit_id"),
        "unit_id": marker.kwargs.get("unit_id") or marker.kwargs.get("case_id"),
        "metric": marker.kwargs.get("metric") or (metrics[0] if len(metrics) == 1 else None),
        "metrics": metrics,
    }


def _classify_outcome(rep, call) -> dict:
    exc = call.excinfo.value if call.excinfo is not None else None
    if isinstance(exc, BlackboxBlocked):
        return {
            "passed": False,
            "status": "blocked",
            "failure_type": exc.failure_type,
            "blocked_reason": exc.reason,
            "blocked_cause": exc.cause,
            "invalid_reason": None,
            "message": exc.reason,
        }
    if isinstance(exc, BlackboxInvalid):
        return {
            "passed": False,
            "status": "invalid",
            "failure_type": None,
            "blocked_reason": None,
            "blocked_cause": None,
            "invalid_reason": exc.reason,
            "message": exc.reason,
        }
    if rep.skipped:
        msg = ""
        if isinstance(rep.longrepr, tuple) and len(rep.longrepr) >= 3:
            msg = str(rep.longrepr[2])
        elif rep.longrepr:
            msg = str(rep.longrepr)
        return {
            "passed": False,
            "status": "skipped",
            "failure_type": None,
            "blocked_reason": None,
            "blocked_cause": None,
            "invalid_reason": None,
            "message": msg,
        }
    if rep.failed:
        msg = str(exc) if exc is not None else str(rep.longrepr or "")
        return {
            "passed": False,
            "status": "failed",
            "failure_type": "direct",
            "blocked_reason": None,
            "blocked_cause": None,
            "invalid_reason": None,
            "message": msg,
        }
    return {
        "passed": True,
        "status": "passed",
        "failure_type": None,
        "blocked_reason": None,
        "blocked_cause": None,
        "invalid_reason": None,
        "message": "",
    }


def _write_results(path: str, records_map: dict[str, dict]) -> None:
    if not path:
        return
    stem = Path(path).stem
    module = stem[: -len("_results")] if stem.endswith("_results") else stem
    records = list(records_map.values())
    summary = summarize_blackbox_results(records)
    payload = {
        "schema_version": 2,
        "module": module,
        "tests": records,
        "passed": summary["counts"]["passed"],
        "total": summary["counts"]["total"],
        "status": summary["status"],
        "counts": summary["counts"],
        "execution_errors": summary["execution_errors"],
        "pass_rate": summary["pass_rate"],
        "metrics": summary["metrics"],
        "causal_attribution": summary["causal_attribution"],
    }
    try:
        write_json(path, payload)
    except OSError:
        pass


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    rec_path = _results_output_path()

    teardown_error = None
    if rep.when == "setup":
        if rep.passed:
            return
    elif rep.when == "teardown":
        if not rep.failed:
            return
        teardown_error = {
            "stage": "cleanup",
            "error": (
                str(rep.longrepr)
                if rep.longrepr
                else (str(call.excinfo.value) if call.excinfo is not None else "teardown failed")
            ),
        }
        existing = _SESSION_RECORDS.get(item.nodeid)
        if existing is not None:
            existing.setdefault("execution_errors", []).append(teardown_error)
            ui_results = _extract_ui_results(item)
            if ui_results:
                existing["ui_results"] = ui_results
                for ui_metric in ui_results:
                    if ui_metric not in existing.setdefault("metrics", []):
                        existing["metrics"].append(ui_metric)
            if rec_path:
                _write_results(rec_path, _SESSION_RECORDS)
            return
    elif rep.when != "call":
        return

    gold_meta = _extract_gold_meta(item)
    ui_results = _extract_ui_results(item)
    classified = _classify_outcome(rep, call)
    metrics = list(gold_meta["metrics"]) if gold_meta else []
    for ui_metric in ui_results:
        if ui_metric not in metrics:
            metrics.append(ui_metric)
    rec = {
        "name": item.nodeid,
        "phase": rep.when,
        **classified,
        "execution_errors": [teardown_error] if teardown_error is not None else [],
        "metrics": metrics,
        "gold": gold_meta,
    }
    if ui_results:
        rec["ui_results"] = ui_results
    _SESSION_RECORDS[item.nodeid] = rec
    if rec_path:
        _write_results(rec_path, _SESSION_RECORDS)


def pytest_sessionfinish(session, exitstatus):
    rec_path = _results_output_path()
    if rec_path:
        _write_results(rec_path, _SESSION_RECORDS)


# ── Process isolation & safe launch via native/process.swift ────────────────

def _process_binary() -> str:
    cache_dir = Path(
        os.environ.get("HARNESS_CACHE_DIR")
        or (Path(tempfile.gettempdir()) / "benchmark-harness-bin")
    )
    return build(cache_dir, names=("process",))["process"]


def _parse_launch_args(work_dir=None, extra_args=None) -> list[str]:
    raw = os.environ.get("APP_LAUNCH_ARGS", "").strip()
    args: list[str] = []
    if raw:
        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
                raise ValueError("APP_LAUNCH_ARGS JSON must be a list of strings")
            args.extend(parsed)
        else:
            args.extend(shlex.split(raw))
    if extra_args:
        args.extend(str(item) for item in extra_args)
    return expand_work_templates(args, work_dir) if work_dir else args


def _parse_launch_env(work_dir=None, extra_env=None) -> dict[str, str]:
    env: dict[str, str] = {}
    raw = os.environ.get("APP_LAUNCH_ENV", "").strip()
    if raw:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()
        ):
            raise ValueError("APP_LAUNCH_ENV must be a JSON object of string key/value pairs")
        env.update(parsed)
    if extra_env:
        for key, value in extra_env.items():
            env[str(key)] = str(value)
    if work_dir:
        env = expand_work_templates(env, work_dir)
        env.setdefault("APP_WORK_DIR", str(work_dir))
    return env


def _launched_pids_path(work_dir=None) -> Path | None:
    """Resolve the case-level `launched_pids.json` path shared with `metric_runner.py`."""
    explicit = os.environ.get("GOLD_LAUNCHED_PIDS_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    for env_key in ("GOLD_CASE_RESULT", "GOLD_UI_CAPTURE_DIR", "BLACKBOX_RESULTS_FILE"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            return Path(raw).expanduser().resolve().parent / "launched_pids.json"
    if work_dir:
        return Path(work_dir).expanduser().resolve() / "launched_pids.json"
    return None


def _read_launched_pids(pids_path: Path) -> list[dict]:
    if not pids_path.is_file():
        return []
    try:
        data = read_json(pids_path)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and isinstance(item.get("pid"), int)]


def _record_launched_pid(
    pid: int,
    app_path: str,
    bundle_id: str | None,
    *,
    work_dir=None,
) -> Path | None:
    pids_path = _launched_pids_path(work_dir=work_dir)
    if pids_path is None:
        return None
    entries = [item for item in _read_launched_pids(pids_path) if item.get("pid") != int(pid)]
    entries.append({
        "pid": int(pid),
        "app_path": str(app_path),
        "bundle_id": bundle_id or None,
    })
    write_json(pids_path, entries)
    _PID_REGISTRY_PATHS[int(pid)] = pids_path
    return pids_path


def _unrecord_launched_pid(pid: int) -> None:
    pids_path = _PID_REGISTRY_PATHS.pop(int(pid), None) or _launched_pids_path()
    if pids_path is None or not pids_path.is_file():
        return
    entries = [item for item in _read_launched_pids(pids_path) if item.get("pid") != int(pid)]
    try:
        write_json(pids_path, entries)
    except OSError:
        pass


def _read_bundle_id(app_path: str) -> str | None:
    plist_path = Path(app_path) / "Contents/Info.plist"
    if not plist_path.is_file():
        return None
    try:
        with plist_path.open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    raw = info.get("CFBundleIdentifier") if isinstance(info, dict) else None
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _check_conflicting_instances(
    process_bin: str,
    resolved_app: str,
    bundle_id: str | None,
) -> None:
    """Query `process.swift list` and fail fast if a conflicting app instance is already running."""
    proc = subprocess.run(
        [process_bin, "list"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Failed to query running apps before launch: {detail}")
    try:
        running = json.loads(proc.stdout)
    except ValueError as error:
        raise RuntimeError(f"Invalid process list response before launch: {error}") from error
    if not isinstance(running, list):
        raise RuntimeError("Invalid process list response before launch: expected JSON list")

    conflicts: list[dict] = []
    self_pid = os.getpid()
    for item in running:
        if not isinstance(item, dict) or item.get("terminated") is True:
            continue
        raw_pid = item.get("pid")
        if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0 or raw_pid == self_pid:
            continue
        item_bundle = item.get("bundle_id")
        item_bundle_str = item_bundle.strip() if isinstance(item_bundle, str) else ""
        item_app = canonical_app_path(item.get("app_path"))
        same_bundle = bool(bundle_id and item_bundle_str and item_bundle_str == bundle_id)
        same_path = bool(item_app and item_app == resolved_app)
        if same_bundle or same_path:
            conflicts.append({
                "pid": raw_pid,
                "bundle_id": item_bundle_str or None,
                "app_path": item_app or item.get("app_path"),
            })
    if conflicts:
        desc = ", ".join(
            f"pid={c['pid']} (bundle_id={c['bundle_id'] or '?'}, app_path={c['app_path'] or '?'})"
            for c in conflicts
        )
        raise RuntimeError(
            f"Conflicting running instance(s) detected for {resolved_app} "
            f"(bundle_id={bundle_id or '?'}): {desc}. "
            "Close existing instances before launching the candidate app."
        )


def _wait_process_dead(pid: int, timeout: float = 0.5, interval: float = 0.05) -> bool:
    if not helpers.is_process_running(pid):
        return True
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        time.sleep(interval)
        if not helpers.is_process_running(pid):
            return True
    return not helpers.is_process_running(pid)


def _stop_app(process_bin: str, pid: int, app_path: str) -> None:
    """Gracefully terminate a launched app instance, falling back to kill, and verify termination.

    Raises RuntimeError if termination fails and the process stays alive.
    """
    if not pid or pid <= 0:
        return
    if not helpers.is_process_running(pid):
        _unrecord_launched_pid(pid)
        return

    stop_error: str | None = None
    try:
        res = subprocess.run(
            [process_bin, "stop", str(pid), app_path],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode == 0 and _wait_process_dead(pid, timeout=0.5):
            _unrecord_launched_pid(pid)
            return
        if not helpers.is_process_running(pid):
            _unrecord_launched_pid(pid)
            return
        detail = (res.stderr or res.stdout or "").strip()
        stop_error = f"stop exit={res.returncode}" + (f" ({detail})" if detail else "")
    except (subprocess.SubprocessError, OSError) as error:
        stop_error = f"stop raised {type(error).__name__}: {error}"
        if not helpers.is_process_running(pid):
            _unrecord_launched_pid(pid)
            return

    kill_error: str | None = None
    try:
        kill_res = subprocess.run(
            [process_bin, "kill", str(pid), app_path],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if kill_res.returncode == 0 and _wait_process_dead(pid, timeout=0.5):
            _unrecord_launched_pid(pid)
            return
        if not helpers.is_process_running(pid):
            _unrecord_launched_pid(pid)
            return
        detail = (kill_res.stderr or kill_res.stdout or "").strip()
        kill_error = f"kill exit={kill_res.returncode}" + (f" ({detail})" if detail else "")
    except (subprocess.SubprocessError, OSError) as error:
        kill_error = f"kill raised {type(error).__name__}: {error}"
        if not helpers.is_process_running(pid):
            _unrecord_launched_pid(pid)
            return

    if not helpers.is_process_running(pid):
        _unrecord_launched_pid(pid)
        return

    reasons = "; ".join(part for part in (stop_error, kill_error) if part)
    raise RuntimeError(
        f"Failed to terminate launched app PID {pid} ({app_path}); process is still alive"
        + (f" [{reasons}]" if reasons else "")
    )


def _launch_app(app_path, work_dir=None, extra_args=None, extra_env=None):
    """Launch an isolated instance of the candidate `.app` via `native/process.swift`.

    Returns `(pid, resolved_app_path, process_bin)`.
    Enforces desktop unlock guard, detects conflicting running instances before launch,
    and atomically persists launched PIDs in `launched_pids.json` for timeout cleanup.
    Never kills existing user apps or modifies `~/Library`.
    """
    if not app_path:
        pytest.fail("No APP_PATH set — cannot launch app")
    helpers.check_desktop_unlocked()
    resolved_app = canonical_app_path(app_path) or os.path.abspath(app_path)
    target_bundle_id = _read_bundle_id(resolved_app)
    process_bin = _process_binary()
    _check_conflicting_instances(process_bin, resolved_app, target_bundle_id)
    launch_args = _parse_launch_args(work_dir=work_dir, extra_args=extra_args)
    launch_env = _parse_launch_env(work_dir=work_dir, extra_env=extra_env)

    with tempfile.TemporaryDirectory(prefix="blackbox-launch-") as staging:
        req_path = Path(staging) / "launch.json"
        write_json(
            req_path,
            {
                "path": resolved_app,
                "arguments": launch_args,
                "environment": launch_env,
                "activate": True,
            },
        )
        proc = subprocess.run(
            [process_bin, "launch", str(req_path)],
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
    if proc.returncode != 0:
        pytest.fail(
            f"Failed to launch {resolved_app}: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    try:
        launched = json.loads(proc.stdout)
        pid = int(launched["pid"])
    except (ValueError, KeyError, TypeError) as error:
        pytest.fail(f"Invalid launch response for {resolved_app}: {error}")

    launched_path = launched.get("app_path") or resolved_app
    raw_bid = launched.get("bundle_id")
    launched_bundle_id = (raw_bid.strip() if isinstance(raw_bid, str) and raw_bid.strip() else None) or target_bundle_id
    _record_launched_pid(pid, launched_path, launched_bundle_id, work_dir=work_dir)

    ready = subprocess.run(
        [process_bin, "ready", str(pid), launched_path],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if ready.returncode != 0:
        try:
            _stop_app(process_bin, pid, launched_path)
        except RuntimeError as stop_err:
            pytest.fail(
                f"Launched app (PID {pid}) did not become ready "
                f"({ready.stderr.strip() or ready.stdout.strip()}); "
                f"and cleanup failed: {stop_err}"
            )
        pytest.fail(
            f"Launched app (PID {pid}) did not become ready: "
            f"{ready.stderr.strip() or ready.stdout.strip()}"
        )
    return pid, launched_path, process_bin


def _ensure_ax_permission():
    """Verify Accessibility permission for the current test without aborting the session."""
    try:
        import ApplicationServices
    except ImportError:
        mark_invalid(
            "ApplicationServices (pyobjc) is not installed; install with: uv sync --extra blackbox"
        )
    trusted = ApplicationServices.AXIsProcessTrusted()
    if not trusted:
        mark_invalid("Process does not have Accessibility permission")


# ── Gold-linked fixtures ────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def gold_dir():
    """Path to the Gold package directory, configured via GOLD_DIR."""
    directory = os.environ.get("GOLD_DIR", "").strip()
    if not directory or not os.path.isdir(directory):
        mark_invalid(f"GOLD_DIR not set or not found: '{directory}'")
    return Path(directory).expanduser().resolve()


@pytest.fixture(scope="session")
def gold_context(gold_dir):
    """Read-only validated v2 GoldContext created from `gold_dir`."""
    formal = os.environ.get("GOLD_INSPECT_DRAFT") != "1"
    allow_validated = os.environ.get("GOLD_ALLOW_VALIDATED") == "1"
    candidate_app = os.environ.get("APP_PATH", "").strip() or None
    try:
        return GoldContext(
            gold_dir,
            formal=formal,
            allow_validated=allow_validated,
            candidate_app_path=candidate_app,
        )
    except (HarnessError, ValueError, OSError) as error:
        mark_invalid(f"Gold 校验失败：{error}")


@pytest.fixture
def record_ui_result(request):
    """Record a structured S1/U1/U2 UI check result onto the current pytest test ledger."""

    def _record(metric: str, result: dict):
        name = str(metric).strip().upper()
        if name not in UI_METRIC_NAMES:
            raise ValueError(f"Unsupported UI metric: {metric!r}; expected one of {UI_METRIC_NAMES}")
        if not isinstance(result, dict):
            raise TypeError(f"UI metric result must be a dict, got {type(result).__name__}")
        request.node.user_properties.append(("ui_result", {"metric": name, "result": result}))
        return result

    return _record


def _save_ax_artifact(source, destination: Path) -> tuple[dict | None, dict | None]:
    if source is None:
        return None, None
    destination.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(source, dict):
        write_json(destination, source)
        return source, {"path": str(destination), "sha256": sha256(destination)}
    if isinstance(source, (str, os.PathLike)):
        src_path = Path(source).expanduser().resolve()
        if src_path != destination:
            shutil.copy2(src_path, destination)
        doc = read_json(destination)
        return doc if isinstance(doc, dict) else None, {"path": str(destination), "sha256": sha256(destination)}
    raise TypeError(f"Unsupported AX snapshot type: {type(source).__name__}")


@pytest.fixture
def capture_ui_checkpoint(request, tmp_path):
    """Capture UI checkpoint evidence (AX, optional before_ax, screenshots) for B ref or C scoring.

    - During `benchmark_gold.py validate` (`GOLD_CAPTURE_UI_REF=1`): saves reference_b artifacts and
      records capture metadata so `validate()` extracts S1 v2 assertions and merges `ui_checks.json`.
    - During Candidate C evaluation: saves candidate artifacts, scores inline against `GoldContext`
      when a matching check exists, records `ui_capture` + `ui_result` properties, and returns
      `{"mode", "check_id", "S1", "U1", "U2"}` without auto-failing business assertions.
    """

    def _capture(
        check_id: str,
        *,
        ax_snapshot=None,
        before_ax=None,
        screenshots=None,
        response_ms=None,
        window_ms=None,
        capture_status: str = "ok",
        label: str = "",
        state_changed=None,
        business_predicates=None,
    ) -> dict:
        cid = identifier(check_id)
        env_dir = os.environ.get("GOLD_UI_CAPTURE_DIR", "").strip()
        base_dir = Path(env_dir).expanduser().resolve() if env_dir else (tmp_path / "ui_captures")
        cp_dir = base_dir / cid
        cp_dir.mkdir(parents=True, exist_ok=True)

        case_id = None
        metric = None
        raw_case = os.environ.get("GOLD_CASE_JSON", "").strip()
        if raw_case:
            try:
                parsed_case = json.loads(raw_case)
                if isinstance(parsed_case, dict):
                    case_id = parsed_case.get("id")
                    metric = parsed_case.get("metric")
            except ValueError:
                pass

        ax_doc, ax_meta = _save_ax_artifact(ax_snapshot, cp_dir / "ax.json")
        before_ax_doc, before_ax_meta = _save_ax_artifact(before_ax, cp_dir / "before_ax.json")

        if screenshots is None:
            raw_shots = []
        elif isinstance(screenshots, (str, os.PathLike, dict)):
            raw_shots = [screenshots]
        else:
            raw_shots = list(screenshots)

        images_meta: list[dict] = []
        for idx, shot in enumerate(raw_shots):
            shot_raw = shot.get("path") if isinstance(shot, dict) else shot
            src_img = Path(shot_raw).expanduser().resolve()
            suffix = src_img.suffix.lower() or ".png"
            dst_img = cp_dir / f"window_{idx}{suffix}"
            if src_img != dst_img:
                shutil.copy2(src_img, dst_img)
            images_meta.append({
                "path": str(dst_img),
                "sha256": sha256(dst_img),
                "format": suffix.lstrip(".") or "png",
            })

        has_u1_fields = (
            response_ms is not None
            or before_ax is not None
            or state_changed is not None
        )
        effective_window_ms = window_ms
        if effective_window_ms is None and has_u1_fields:
            effective_window_ms = 2000

        norm_predicates = None
        if business_predicates is not None:
            if isinstance(business_predicates, bool):
                norm_predicates = "passed" if business_predicates else "failed"
            else:
                norm_predicates = str(business_predicates)

        capture_meta = {
            "check_id": cid,
            "case_id": case_id,
            "metric": metric,
            "label": str(label or ""),
            "capture_status": str(capture_status or "ok"),
            "window_ms": effective_window_ms,
            "response_ms": response_ms,
            "state_changed": state_changed,
            "ax": ax_meta,
            "before_ax": before_ax_meta,
            "images": images_meta,
        }
        if norm_predicates is not None:
            capture_meta["business_predicates"] = norm_predicates
        write_json(cp_dir / "capture.json", capture_meta)
        request.node.user_properties.append(("ui_capture", capture_meta))

        if os.environ.get("GOLD_CAPTURE_UI_REF") == "1":
            return {
                "mode": "reference_capture",
                "check_id": cid,
                "S1": None,
                "U1": None,
                "U2": None,
            }

        s1_res = None
        u1_res = None
        u2_res = None
        gold_dir_env = os.environ.get("GOLD_DIR", "").strip()
        if gold_dir_env and os.path.isdir(gold_dir_env):
            try:
                formal = os.environ.get("GOLD_INSPECT_DRAFT") != "1"
                allow_validated = os.environ.get("GOLD_ALLOW_VALIDATED") == "1"
                candidate_app_env = os.environ.get("APP_PATH", "").strip() or None
                ctx = GoldContext(
                    gold_dir_env,
                    formal=formal,
                    allow_validated=allow_validated,
                    candidate_app_path=candidate_app_env,
                )
                # Align lookup with run-level scoring: match exact check_id or an explicit
                # unambiguous case_id passed as check_id; never remap an unknown check_id.
                check_lookup_id = cid
                ctx.get_ui_check(check_lookup_id)
                s1_res = ctx.score_s1(
                    check_lookup_id,
                    ax_doc,
                    capture_status=capture_status,
                    candidate_app_path=candidate_app_env,
                )
                cand_u1 = {
                    "capture_status": capture_status,
                    "duration_ms": response_ms,
                    "window_ms": effective_window_ms,
                    "state_changed": state_changed,
                    "final_ax": ax_doc,
                    "before_ax": before_ax_doc,
                    "images": images_meta,
                }
                if norm_predicates is not None:
                    cand_u1["business_predicates"] = norm_predicates
                u1_res = ctx.score_u1(
                    check_lookup_id,
                    cand_u1,
                    candidate_before_ax=before_ax_doc,
                    candidate_final_ax=ax_doc,
                )
                u2_res = ctx.score_u2(
                    check_lookup_id,
                    [item["path"] for item in images_meta],
                    capture_status=capture_status,
                )
                for ui_name, ui_payload in (("S1", s1_res), ("U1", u1_res), ("U2", u2_res)):
                    if isinstance(ui_payload, dict):
                        request.node.user_properties.append(
                            ("ui_result", {"metric": ui_name, "result": ui_payload})
                        )
            except (HarnessError, ValueError, OSError):
                pass

        return {
            "mode": "evaluate",
            "check_id": cid,
            "S1": s1_res,
            "U1": u1_res,
            "U2": u2_res,
        }

    return _capture


# ── Safe runtime fixtures ───────────────────────────────────────────────────

@pytest.fixture(scope="session")
def app_path():
    path = os.environ.get("APP_PATH", "")
    if not path or not os.path.isdir(path):
        mark_invalid(
            f"APP_PATH not set or invalid: '{path}'. "
            "Set via: export APP_PATH=/path/to/App.app"
        )
    return os.path.abspath(path)


@pytest.fixture
def fresh_work_dir(tmp_path):
    """Per-test isolated working directory."""
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    return work


def _get_launch_state(node) -> dict:
    state = getattr(node, "_blackbox_launch_state", None)
    if state is None:
        state = {"pids": [], "latest_pid": None}
        node._blackbox_launch_state = state
    return state


class _LazyAXHelper:
    """Lazy AXHelper proxy bound to the latest process started by `launch_app` in this test."""

    def __init__(self, node, *, ready_timeout: float = 45):
        self._lazy_node = node
        self._lazy_ready_timeout = ready_timeout
        self._lazy_cached_pid: int | None = None
        self._lazy_cached_helper = None

    def _resolve(self):
        latest_pid = _get_launch_state(self._lazy_node).get("latest_pid")
        if latest_pid is None:
            raise RuntimeError(
                "Fixture 'ax' is bound to 'launch_app', but launch_app(...) has not been called yet. "
                "Call pid = launch_app(...) before using 'ax', or use the 'ax_for' fixture explicitly."
            )
        if self._lazy_cached_helper is not None and self._lazy_cached_pid == latest_pid:
            return self._lazy_cached_helper
        from .ax_helpers import AXHelper

        helper = AXHelper(latest_pid, wait_for_ready=True, ready_timeout=self._lazy_ready_timeout)
        self._lazy_cached_pid = latest_pid
        self._lazy_cached_helper = helper
        return helper

    def __getattr__(self, name: str):
        return getattr(self._resolve(), name)

    def __repr__(self) -> str:
        latest_pid = _get_launch_state(self._lazy_node).get("latest_pid")
        return f"<LazyAXHelper pid={latest_pid!r}>"


@pytest.fixture
def launch_app(request, app_path, fresh_work_dir):
    """Factory fixture to launch isolated app instances."""
    launched: list[tuple[int, str, str]] = []
    state = _get_launch_state(request.node)

    def _start(*, staged=None, work_dir=None, extra_args=None, extra_env=None):
        wd = work_dir
        args = list(extra_args or [])
        env = dict(extra_env or {})
        if staged is not None:
            wd = wd or staged.get("work_dir")
            args = [*staged.get("arguments", []), *args]
            env = {**staged.get("environment", {}), **env}
        wd = wd or fresh_work_dir
        pid, resolved_app, process_bin = _launch_app(
            app_path, work_dir=wd, extra_args=args, extra_env=env
        )
        launched.append((pid, resolved_app, process_bin))
        state["pids"].append(pid)
        state["latest_pid"] = pid
        return pid

    try:
        yield _start
    finally:
        errors: list[Exception] = []
        for pid, resolved_app, process_bin in reversed(launched):
            try:
                _stop_app(process_bin, pid, resolved_app)
            except Exception as error:
                errors.append(error)
        state["latest_pid"] = None
        if errors:
            if len(errors) == 1:
                raise errors[0]
            raise RuntimeError("; ".join(str(err) for err in errors)) from errors[0]


@pytest.fixture
def app_process(request, app_path, fresh_work_dir):
    state = _get_launch_state(request.node)
    pid, resolved_app, process_bin = _launch_app(app_path, work_dir=fresh_work_dir)
    state["pids"].append(pid)
    state["latest_pid"] = pid
    try:
        yield pid
    finally:
        state["latest_pid"] = None
        _stop_app(process_bin, pid, resolved_app)


@pytest.fixture
def app_window(app_process):
    """Wait for a visible Quartz window (works without Accessibility permission)."""
    win = helpers.wait_for_window(app_process, timeout=15.0)
    if win is None:
        pytest.fail(f"No visible window found for PID {app_process} within 15s")
    return win


@pytest.fixture
def ax_for():
    """Factory fixture returning an `AXHelper` explicitly bound to a given PID or process."""

    def _bind(proc_or_pid, *, wait_for_ready: bool = True, ready_timeout: float = 45, prime: bool = True):
        _ensure_ax_permission()
        helpers.check_desktop_unlocked()
        from .ax_helpers import AXHelper, _resolve_pid_arg

        pid = _resolve_pid_arg(proc_or_pid)
        return AXHelper(pid, wait_for_ready=wait_for_ready, ready_timeout=ready_timeout, prime=prime)

    return _bind


@pytest.fixture
def ax(request):
    _ensure_ax_permission()
    helpers.check_desktop_unlocked()
    if "launch_app" in request.fixturenames:
        return _LazyAXHelper(request.node, ready_timeout=45)
    pid = request.getfixturevalue("app_process")
    from .ax_helpers import AXHelper

    return AXHelper(pid, wait_for_ready=True, ready_timeout=45)


@pytest.fixture
def dump_ax_snapshot(request):
    """Fixture capturing a native `ax.swift dump` AX snapshot (`{"roots": [...]}`) for S1/U1."""
    from . import ax_helpers

    def _dump(pid=None, **kwargs) -> dict:
        target_pid = pid if pid is not None else _get_launch_state(request.node).get("latest_pid")
        if target_pid is None:
            raise RuntimeError(
                "dump_ax_snapshot() requires a pid argument or a prior launch_app()/app_process launch in this test"
            )
        return ax_helpers.dump_ax_snapshot(target_pid, **kwargs)

    return _dump


@pytest.fixture
def check_app_alive(app_process):
    """Opt-in fixture verifying the app did not crash during the test."""
    yield app_process
    if not helpers.is_process_running(app_process):
        pytest.fail(f"App process {app_process} crashed during test")


@pytest.fixture
def check_ax_permission():
    """Opt-in fixture verifying Accessibility permission for the current test."""
    _ensure_ax_permission()


@pytest.fixture(scope="session")
def official_screenshots_dir():
    """Directory containing reference screenshots. Set via OFFICIAL_SCREENSHOTS_DIR."""
    directory = os.environ.get("OFFICIAL_SCREENSHOTS_DIR", "")
    if not directory or not os.path.isdir(directory):
        mark_invalid(f"OFFICIAL_SCREENSHOTS_DIR not set or not found: '{directory}'")
    return directory


@pytest.fixture(scope="session")
def recreated_screenshots_dir(tmp_path_factory):
    """Temporary directory for candidate app screenshots during the test run."""
    return str(tmp_path_factory.mktemp("recreated_screenshots"))
