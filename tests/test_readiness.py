import subprocess
import sys
from pathlib import Path

import pytest

import readiness
from benchmark_harness.core import HarnessError, now, read_json, write_json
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


def test_external_evaluation_command_is_not_exposed():
    result = subprocess.run([sys.executable, str(SCRIPTS / "harness.py"), "test", "--candidate", "/unrelated.app"],
                            capture_output=True, text=True)
    assert result.returncode == 2 and "invalid choice" in result.stderr
