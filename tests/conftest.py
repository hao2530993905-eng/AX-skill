"""Synthetic fixtures for Skill tools only; never target-application Gold evidence."""
import json
import plistlib
import sys
from pathlib import Path

import pytest

import readiness
from benchmark_harness.core import sha256, write_json


@pytest.fixture
def project(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("Real app_identity fixture requires macOS codesign")
    root = tmp_path / "project"
    source = tmp_path / "source"
    source.mkdir()
    program = '''#!/usr/bin/env python3
import json, sys
from pathlib import Path
command, location = sys.argv[1:3]
path = Path(location)
if command == "write":
    value = json.loads(sys.argv[3])
    if value.get("parent") == "missing":
        print(json.dumps({"error":"missing_parent"}))
        raise SystemExit(1)
    path.write_text(json.dumps(value, ensure_ascii=False))
    print(json.dumps(value, ensure_ascii=False))
elif command == "read":
    print(path.read_text())
elif command == "export":
    Path(sys.argv[3]).write_text(path.read_text())
    print(json.dumps({"exported":True}))
'''
    (source / "main.py").write_text(program)
    app = tmp_path / "ToolFixture.app"
    executable = app / "Contents/MacOS/ToolFixture"
    executable.parent.mkdir(parents=True)
    executable.write_text(program)
    executable.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": "ToolFixture", "CFBundleIdentifier": "local.axskill.tool-fixture",
        "CFBundleName": "ToolFixture", "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
    }))
    write_json(root / ".ax-skill/project.json", {"schema_version": 1, "mode": "existing-b", "source": str(source),
               "source_paths": ["main.py"], "reference": str(app)})
    snapshot = {"roots": [{"role": "AXWindow", "children": [{"role": "AXGroup", "title": "Editor", "children": [
        {"role": "AXTextArea", "title": "Body", "value": "Ω", "enabled": True,
         "actions": ["AXPress"], "children": []}]}]}]}
    write_json(root / "evidence/body.ax.json", snapshot)
    write_json(root / "contracts/ax-contract.json", {"schema_version": 1, "contract_version": "1.0", "states": [{
        "id": "saved", "reach": "synthetic tool fixture", "snapshot": "evidence/body.ax.json", "controls": [{
            "id": "body", "selector": {"role": "AXTextArea", "name": "Body", "ancestor": {"role": "AXGroup", "name": "Editor"}},
            "attributes": {"value": "Ω", "enabled": True}, "required_attributes": ["value"], "actions": ["AXPress"],
        }]}]})
    write_json(root / "data-interfaces.json", {"schema_version": 1, "interface_version": "1.0",
        "persistence_mode": "persistent_storage",
        "entrypoints": [{"id": "cli", "kind": "cli", "invocation": "EXEC COMMAND FILE [VALUE]"}],
        "response_envelope": {"format": "json", "fields": {"id": "string", "text": "string", "error": "string|null"}},
        "settings_keys": {}, "format_enums": {},
        "interfaces": [
            {"name": "record.read", "category": "read", "entrypoint": "cli", "invocation": "EXEC read FILE",
             "parameters": [{"name": "file", "type": "path", "required": True}],
             "returns": {"type": "object", "fields": {"id": "string", "text": "string"}}, "storage_backed": True},
            {"name": "record.write", "category": "write", "entrypoint": "cli", "invocation": "EXEC write FILE VALUE",
             "parameters": [{"name": "file", "type": "path", "required": True},
                            {"name": "value", "type": "object", "required": True}],
             "returns": {"type": "object", "fields": {"id": "string", "text": "string"}}},
            {"name": "record.export", "category": "export", "entrypoint": "cli", "invocation": "EXEC export FILE OUTPUT",
             "parameters": [{"name": "file", "type": "path", "required": True},
                            {"name": "output", "type": "path", "required": True}],
             "returns": {"type": "object", "fields": {"exported": "boolean"}}},
        ]})
    (root / "public-contract.md").write_text("Synthetic tool fixture public contract, not evidence about any target app.\n")
    write_json(root / "testability/inventory.json", {"schema_version": 1, "capabilities": [{
        "id": "body", "description": "synthetic persisted record for tool validation", "status": "verified",
        "included": True, "persistent": True, "interaction": "ui", "metrics": ["F1", "F2", "D1", "D3", "D4"],
    }]})
    evidence = root / "evidence/command.json"
    write_json(evidence, {"fixture": "tool test only", "text": "Ω"})
    checks = []
    for kind, targets in (("ax_actions", ["ax:saved.body"]),
                          ("save_reopen", []), ("regression", [])):
        checks.append({"id": kind, "kind": kind, "status": "passed", "command": "synthetic fixture for gate unit test",
                       "capabilities": ["body"], "targets": targets, "expected": {"text": "Ω"}, "actual": {"text": "Ω"},
                       "evidence": [{"path": "evidence/command.json", "sha256": sha256(evidence)}]})
    sample = {"id": "r1", "text": "Ω"}
    saved = root / "evidence/saved.json"
    write_json(saved, sample)
    checks.append({"id": "read", "kind": "data_read", "capabilities": ["body"], "targets": ["data:record.read"],
                   "command": ["{executable}", "read", "{project}/evidence/saved.json"],
                   "entity": "Record", "expected": sample,
                   "evidence": [{"path": "evidence/saved.json", "sha256": sha256(saved)}]})
    model = {"entities": {"Record": {"keys": ["id"], "fields": ["id", "text"], "references": {}}}}
    write_json(root / "testability/verification.json", {"schema_version": 1, "fingerprints": readiness.fingerprints(root),
                                                       "entity_model": model, "checks": checks})
    readiness.check(root, run_data=True)
    return root


def refresh_fingerprints(project):
    path = Path(project) / "testability/verification.json"
    doc = json.loads(path.read_text())
    doc["fingerprints"] = readiness.fingerprints(project)
    write_json(path, doc)
