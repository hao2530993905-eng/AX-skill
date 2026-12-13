import subprocess
import sys
from pathlib import Path

import pytest

import readiness
from benchmark_harness.core import HarnessError, now, read_json, sha256, write_json
from conftest import refresh_fingerprints

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def seal_fixture(project):
    result = readiness.check(project)
    write_json(project / ".ax-skill/reference-lock.json", {"locked_at": now(), "binding": result["binding"]})


def test_lock_cli_validates_complete_evidence(project):
    result = subprocess.run([sys.executable, str(SCRIPTS / "readiness.py"), "lock", str(project)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert readiness.binding(project)["mode"] == "existing-b"


def test_modified_source_invalidates_receipt_and_lock(project):
    seal_fixture(project)
    cfg = readiness.config(project)
    (Path(cfg["source"]) / "main.py").write_text("changed implementation\n")
    with pytest.raises(HarnessError, match="验证记录"):
        readiness.binding(project)


def test_modified_app_invalidates_receipt(project):
    cfg = readiness.config(project)
    (Path(cfg["reference"]) / "Contents/new-resource").write_text("changed artifact")
    with pytest.raises(HarnessError, match="验证记录"):
        readiness.check(project)


def test_tampered_execution_evidence_rejected(project):
    (project / "evidence/command.json").write_text('{"text":"wrong"}')
    with pytest.raises(HarnessError, match="证据已变更"):
        readiness.check(project)


def test_failed_actual_is_rejected_even_if_status_passed(project):
    path = project / "testability/verification.json"
    doc = read_json(path)
    doc["checks"][0]["actual"] = {"text": "wrong"}
    write_json(path, doc)
    with pytest.raises(HarnessError, match="实测结果"):
        readiness.check(project)


def test_ax_action_declaration_does_not_replace_execution_evidence(project):
    path = project / "testability/verification.json"
    doc = read_json(path)
    doc["checks"][0]["targets"] = []
    write_json(path, doc)
    with pytest.raises(HarnessError, match="尚未真实验证"):
        readiness.check(project)


def test_missing_reopen_rejected(project):
    path = project / "testability/verification.json"
    doc = read_json(path)
    doc["checks"] = [c for c in doc["checks"] if c["kind"] != "save_reopen"]
    write_json(path, doc)
    with pytest.raises(HarnessError, match="save_reopen"):
        readiness.check(project)


def test_unknown_capability_cannot_be_silently_included(project):
    path = project / "testability/inventory.json"
    doc = read_json(path)
    doc["capabilities"][0]["status"] = "unverified"
    write_json(path, doc)
    refresh_fingerprints(project)
    with pytest.raises(HarnessError, match="真实验证"):
        readiness.check(project)


def test_unverified_exclusion_requires_reason(project):
    path = project / "testability/inventory.json"
    doc = read_json(path)
    doc["capabilities"].append({"id": "future", "description": "unknown", "status": "unverified", "included": False,
                                "persistent": False, "interaction": "ui", "metrics": []})
    write_json(path, doc)
    refresh_fingerprints(project)
    with pytest.raises(HarnessError, match="reason"):
        readiness.check(project)


def test_evidence_cannot_escape_project(project):
    doc = read_json(project / "testability/verification.json")
    doc["checks"][0]["evidence"][0]["path"] = "../source/main.py"
    write_json(project / "testability/verification.json", doc)
    with pytest.raises(HarnessError, match="越界"):
        readiness.check(project)


def test_public_contract_change_invalidates_old_lock_even_after_fingerprint_refresh(project):
    seal_fixture(project)
    (project / "public-contract.md").write_text("Changed public contract")
    refresh_fingerprints(project)
    with pytest.raises(HarnessError, match="锁版已失效"):
        readiness.binding(project)


def test_source_symlink_escape_rejected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    other = tmp_path / "other.py"
    other.write_text("x=1")
    (source / "link.py").symlink_to(other)
    with pytest.raises(HarnessError, match="越界"):
        readiness.source_digest(source, ["link.py"])


def test_b_replay_rejects_external_application_override(project):
    result = subprocess.run([sys.executable, str(SCRIPTS / "harness.py"), "replay", str(project),
                             "--candidate", "/unrelated.app"], capture_output=True, text=True)
    assert result.returncode == 2 and "unrecognized arguments" in result.stderr


@pytest.mark.parametrize("command", [("test",), ("blackbox", "run")])
def test_external_evaluation_uses_upstream_options(command):
    result = subprocess.run([sys.executable, str(SCRIPTS / "harness.py"), *command, "--help"],
                            capture_output=True, text=True, check=True)
    for option in ("--candidate", "--gold", "--metric", "--case", "--tests", "--allow-validated"):
        assert option in result.stdout


def set_query_fixture(project, payload, expected):
    path = project / "testability/verification.json"
    report = read_json(path)
    item = next(c for c in report["checks"] if c["kind"] == "data_read")
    sample = project / "evidence/saved.json"
    write_json(sample, payload)
    item["evidence"][0]["sha256"] = sha256(sample)
    item["expected"] = expected
    write_json(path, report)


@pytest.mark.parametrize("actual", [{"count": 1}, {"id": "r1"}, [], {"ok": True}])
def test_incomplete_reads_fail_even_when_expected_matches(project, actual):
    set_query_fixture(project, actual, actual)
    with pytest.raises(HarnessError, match="业务字段|实测业务记录|声明返回类型"):
        readiness.check(project, run_data=True)


def test_real_stdout_overrides_claimed_pass_and_failed_retry_expires_results(project):
    path = project / "testability/verification.json"
    report = read_json(path)
    item = report["checks"][-1]
    item.update(expected={"id": "r1", "text": "wrong"}, status="passed")
    item["actual"] = item["expected"]
    write_json(path, report)
    with pytest.raises(HarnessError, match="实测结果"):
        readiness.check(project, run_data=True)
    with pytest.raises(HarnessError, match="run-data-checks"):
        readiness.check(project)


def test_public_read_must_invoke_registered_app(project):
    path = project / "testability/verification.json"
    report = read_json(path)
    report["checks"][-1]["command"] = ["/bin/echo", "unrelated"]
    write_json(path, report)
    with pytest.raises(HarnessError, match="executable"):
        readiness.check(project, run_data=True)


def test_edited_data_observation_rechecked_before_lock(project):
    path = project / "testability/data-results.json"
    result = read_json(path)
    result["stdout"]["read"] = '{"id":"r1","text":"truncated"}'
    write_json(path, result)
    with pytest.raises(HarnessError, match="实测结果"):
        readiness.check(project)


def test_query_contract_and_linked_records(project):
    path = project / "data-interfaces.json"
    contract = read_json(path)
    contract["response_envelope"] = {"format": "json", "ok_field": "ok", "data_field": "data"}
    contract["interfaces"][0]["returns"] = {"type": "object", "fields": {"items": "array"}}
    write_json(path, contract)
    refresh_fingerprints(project)
    path = project / "testability/verification.json"
    report = read_json(path)
    model = report["entity_model"]["entities"]["Record"]
    model["fields"].append("parent")
    model["references"]["parent"] = "Record.id"
    report["checks"][-1]["select"] = ["items"]
    write_json(path, report)
    rows = [{"id": "a", "text": "A", "parent": None}, {"id": "b", "text": "B", "parent": "a"}]
    payload = {"ok": True, "data": {"items": rows}}
    set_query_fixture(project, payload, rows)
    assert readiness.check(project, run_data=True)["data"]["entities"] == ["Record"]
    payload["ok"] = False
    set_query_fixture(project, payload, rows)
    with pytest.raises(HarnessError, match="接口返回失败"):
        readiness.check(project, run_data=True)
    payload["ok"] = True
    rows[1]["parent"] = "missing"
    set_query_fixture(project, payload, rows)
    with pytest.raises(HarnessError, match="引用目标"):
        readiness.check(project, run_data=True)


def test_stateless_exemption_checks_all_persistent_capabilities(project):
    write_json(project / "data-interfaces.json", {
        "schema_version": 1, "interface_version": "1.0", "interfaces": [], "not_applicable": True,
        "not_applicable_reason": "This application displays transient session information only and stores no business data.",
    })
    path = project / "testability/inventory.json"
    scope = read_json(path)
    scope["capabilities"][0].update(persistent=False, metrics=["F1"])
    write_json(path, scope)
    report_path = project / "testability/verification.json"
    report = read_json(report_path)
    report.pop("entity_model")
    report["checks"] = [c for c in report["checks"] if c["kind"] != "data_read"]
    write_json(report_path, report)
    refresh_fingerprints(project)
    assert readiness.check(project, run_data=True)["data"]["not_applicable"]
    scope["capabilities"].append(dict(scope["capabilities"][0], id="other", persistent=True,
                                      included=False, reason="Outside selected formal tests"))
    write_json(path, scope)
    refresh_fingerprints(project)
    with pytest.raises(HarnessError, match="持久化能力"):
        readiness.check(project)


def test_declared_count_only_cannot_describe_record_query(project):
    path = project / "data-interfaces.json"
    contract = read_json(path)
    contract["interfaces"][0]["returns"]["fields"] = {"count": "integer"}
    write_json(path, contract)
    refresh_fingerprints(project)
    with pytest.raises(HarnessError, match="returns.fields"):
        readiness.check(project, run_data=True)


def test_adapter_calls_registered_b_and_is_bound_to_the_result(project):
    path = project / "testability/verification.json"
    report = read_json(path)
    report["checks"][-1].update(adapter="testability/query.py", command=["{app}", "{project}/evidence/saved.json"])
    adapter = project / "testability/query.py"
    adapter.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "subprocess.run([Path(sys.argv[1]) / 'Contents/MacOS/ToolFixture', 'read', sys.argv[2]], check=True)\n"
    )
    write_json(path, report)
    readiness.check(project, run_data=True)
    assert readiness.check(project)["passed"]
    adapter.write_text("raise RuntimeError()\n")
    with pytest.raises(HarnessError, match="run-data-checks"):
        readiness.check(project)
