"""One declared Gold case per pytest process; keep business, cleanup, and UI capture outcomes apart."""
from __future__ import annotations

import faulthandler
import json
import os
import signal
import sys
from pathlib import Path

import pytest

from .core import now, write_json
from .ui_scoring import UI_METRIC_NAMES


_FAULT_LOG_HANDLE = None


def _enable_timeout_faulthandler() -> None:
    """Enable faulthandler and register SIGUSR1 traceback dumping bypassing pytest fd capture."""
    global _FAULT_LOG_HANDLE
    stream = None
    log_path = os.environ.get("GOLD_CASE_LOG", "").strip()
    if log_path:
        try:
            target = Path(log_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            if _FAULT_LOG_HANDLE is not None and not _FAULT_LOG_HANDLE.closed:
                stream = _FAULT_LOG_HANDLE
            else:
                _FAULT_LOG_HANDLE = target.open("a", encoding="utf-8")
                stream = _FAULT_LOG_HANDLE
        except OSError:
            stream = None
    if stream is None:
        stream = sys.__stderr__ if sys.__stderr__ is not None else sys.stderr
    if stream is None:
        return
    try:
        faulthandler.enable(file=stream, all_threads=True)
    except (OSError, ValueError, AttributeError, RuntimeError):
        pass
    if hasattr(signal, "SIGUSR1"):
        try:
            faulthandler.register(signal.SIGUSR1, file=stream, all_threads=True, chain=False)
        except (OSError, ValueError, AttributeError, RuntimeError):
            pass


def _persist_result(record: dict) -> None:
    target = os.environ.get("GOLD_CASE_RESULT")
    if target:
        write_json(Path(target), record)


def _mark_stage(config, stage_name: str) -> None:
    record = getattr(config, "_metric_result", None)
    if not isinstance(record, dict):
        return
    record["last_stage"] = stage_name
    stages = record.setdefault("stages", [])
    if not stages or stages[-1].get("stage") != stage_name:
        stages.append({"stage": stage_name, "at": now()})
    _persist_result(record)


@pytest.fixture
def gold_case():
    """The case's own preconditions, operations and acceptance criteria, without episode lookup."""
    return json.loads(os.environ["GOLD_CASE_JSON"])


def pytest_configure(config):
    _enable_timeout_faulthandler()
    config._metric_result = {
        "status": "not_evaluated",
        "execution_errors": [],
        "ui_captures": {},
        "ui_results": {},
        "last_stage": "import",
        "stages": [{"stage": "import", "at": now()}],
    }
    _persist_result(config._metric_result)


def pytest_collection_finish(session):
    if len(session.items) != 1:
        raise pytest.UsageError("每个 Gold 用例必须对应一个独立 pytest 节点，禁止用参数展开虚增数量")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _mark_stage(item.config, "setup")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item):
    _mark_stage(item.config, "call")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    _mark_stage(item.config, "teardown")


def _collect_ui_properties(item):
    captures = {}
    grouped_results: dict[str, list[dict]] = {}

    def _add_result(metric_raw, payload):
        metric = str(metric_raw).strip().upper()
        if metric in UI_METRIC_NAMES and isinstance(payload, dict):
            grouped_results.setdefault(metric, []).append(payload)

    for key, value in getattr(item, "user_properties", ()) or ():
        if key == "ui_capture" and isinstance(value, dict):
            cid = value.get("check_id") or value.get("id")
            if isinstance(cid, str) and cid:
                captures[cid] = value
        elif key == "ui_result" and isinstance(value, dict):
            _add_result(value.get("metric", ""), value.get("result"))
        elif key == "ui_results":
            if isinstance(value, dict):
                for m_key, m_val in value.items():
                    if isinstance(m_val, dict):
                        _add_result(m_key, m_val)
                    elif isinstance(m_val, list):
                        for entry in m_val:
                            _add_result(m_key, entry)
            elif isinstance(value, list):
                for entry in value:
                    if isinstance(entry, dict):
                        _add_result(
                            entry.get("metric", ""),
                            entry.get("result") if isinstance(entry.get("result"), dict) else entry,
                        )
        elif isinstance(key, str) and key.strip().upper() in UI_METRIC_NAMES and isinstance(value, dict):
            _add_result(key, value)

    ui_results = {
        metric: entries[0] if len(entries) == 1 else entries
        for metric, entries in grouped_results.items()
    }
    return captures, ui_results


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    record = item.config._metric_result
    if report.when == "teardown":
        if report.failed:
            record["execution_errors"].append({"stage": "cleanup", "error": str(report.longrepr)})
    elif report.when == "call" or (report.when == "setup" and not report.passed):
        error = call.excinfo.value if call.excinfo else None
        error_name = type(error).__name__ if error else ""
        status = (
            "blocked"
            if error_name == "BlackboxBlocked"
            else "invalid"
            if error_name == "BlackboxInvalid"
            else "skipped"
            if report.skipped
            else "passed"
            if report.passed
            else "invalid"
            if report.when == "setup"
            else "failed"
        )
        record.update(
            status=status,
            stage=report.when,
            nodeid=item.nodeid,
            message=str(report.longrepr) if report.longrepr else "",
        )

    captures, ui_results = _collect_ui_properties(item)
    if captures:
        record.setdefault("ui_captures", {}).update(captures)
    if ui_results:
        record.setdefault("ui_results", {}).update(ui_results)

    target = os.environ.get("GOLD_CASE_RESULT")
    if target:
        write_json(Path(target), record)


def pytest_sessionfinish(session, exitstatus):
    record = session.config._metric_result
    record["pytest_exit_code"] = int(exitstatus)
    if record["status"] == "not_evaluated":
        record.update(status="invalid", message="pytest 未执行目标用例")
    target = os.environ.get("GOLD_CASE_RESULT")
    if target:
        write_json(target, record)
