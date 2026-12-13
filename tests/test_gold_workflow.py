"""Exercise real subprocess Gold production using the synthetic tool fixture.

This validates the Skill's pipeline, not any office application's business behavior.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import readiness
from benchmark_harness import metric_gold, ui_scoring
from benchmark_harness.core import HarnessError, read_json, write_json

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def cli(script, *args, success=True):
    result = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True, timeout=60)
    if success:
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)
    assert result.returncode != 0, result.stdout
    return result


HELPERS = '''import json
import plistlib
import subprocess
from pathlib import Path

def call(app, command, file, value=None):
    app=Path(app)
    with (app/'Contents/Info.plist').open('rb') as handle:
        executable=plistlib.load(handle)['CFBundleExecutable']
    args=[str(app/'Contents/MacOS'/executable), command, str(file)]
    if value is not None:
        args.append(json.dumps(value,ensure_ascii=False) if command=='write' else str(value))
    return subprocess.run(args,capture_output=True,text=True,timeout=10)

def store(app,file,value):
    result=call(app,'write',file,value)
    assert result.returncode==0, result.stderr
    return json.loads(result.stdout)

def read(app,file):
    result=call(app,'read',file)
    assert result.returncode==0, result.stderr
    return json.loads(result.stdout)

'''

CASES = {
    "F1": [
        ("F1_CREATE", "test_create", "create record", '''def test_create(app_path,fresh_work_dir):
    expected={'text':'Ω 原文','order':0}
    assert store(app_path,fresh_work_dir/'record.json',expected)==expected
'''),
        ("F1_CLEAR", "test_clear", "clear record content", '''def test_clear(app_path,fresh_work_dir):
    file=fresh_work_dir/'record.json'
    store(app_path,file,{'text':'original'})
    assert store(app_path,file,{'text':''})=={'text':''}
'''),
    ],
    "F2": [("F2_CREATE_CLEAR", "test_workflow", "continuous document-state workflow", '''def test_workflow(app_path,fresh_work_dir):
    file=fresh_work_dir/'record.json'
    created=store(app_path,file,{'text':'workflow'})
    assert read(app_path,file)==created
    store(app_path,file,{'text':''})
    assert read(app_path,file)=={'text':''}
''')],
    "D1": [("D1_REOPEN", "test_reopen", "read persisted record in independent process", '''def test_reopen(app_path,fresh_work_dir):
    file=fresh_work_dir/'record.json'
    expected={'text':'持久化 Ω','order':3}
    store(app_path,file,expected)
    assert read(app_path,file)==expected
    assert read(app_path,file)==expected
''')],
    "D3": [("D3_ATOMIC", "test_atomic", "invalid relationship keeps previous persisted data", '''def test_atomic(app_path,fresh_work_dir):
    file=fresh_work_dir/'record.json'
    expected={'text':'unchanged'}
    store(app_path,file,expected)
    result=call(app_path,'write',file,{'text':'bad','parent':'missing'})
    assert result.returncode==1
    assert json.loads(result.stdout)=={'error':'missing_parent'}
    assert read(app_path,file)==expected
''')],
    "D4": [("D4_EXPORT", "test_export", "parse actual exported external JSON content", '''def test_export(app_path,fresh_work_dir):
    file=fresh_work_dir/'record.json'
    output=fresh_work_dir/'external.json'
    expected={'text':'外部 "Ω"','order':4}
    store(app_path,file,expected)
    result=call(app_path,'export',file,output)
    assert result.returncode==0
    assert json.loads(output.read_text())==expected
''')],
}


def make_inputs(project):
    for metric, entries in CASES.items():
        source = project / f"inputs/{metric}/test_program.py"
        source.parent.mkdir(parents=True)
        source.write_text(HELPERS + "\n".join(e[3] for e in entries))
        cases = []
        for cid, function, goal, _ in entries:
            case = {"id": cid, "goal": goal, "preconditions": ["isolated synthetic tool fixture"], "steps": [goal],
                    "checks": [{"claim": goal, "expected": "full typed content agrees"}],
                    "test": f"tests/test_program.py::{function}", "timeout": 30}
            if metric == "F2":
                case["continuous"] = True
                case["steps"] = [{"f1_id": "F1_CREATE", "action": "create same workflow document"},
                                 {"f1_id": "F1_CLEAR", "action": "clear the just-created document"}]
            cases.append(case)
        doc = {"gold_id": "TOOL_PIPELINE_FIXTURE", "version": "v1", "cases": cases,
               "files": {"tests/test_program.py": str(source.relative_to(project))},
               "minimums": {"F1": 2, "F2": 1, "D1": 1, "D3": 1, "D4": 1},
               "minimums_reason": "Synthetic infrastructure smoke suite only; not a target-app benchmark.",
               "minimums_per_metric_reasons": {
                   m: "A minimal synthetic infrastructure fixture, never evidence for target-app coverage."
                   for m in CASES},
               "gui_coverage_reason": "This infrastructure fixture is a command-line executable with no graphical user interface."}
        write_json(project / f"inputs/{metric}.json", doc)


def test_generate_validate_and_replay_on_b_preserves_partial_package(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    # The tool fixture has no GUI; it must not pass the new GUI-only F2 gate.
    metrics = ("F1", "D1", "D3", "D4")
    for metric in metrics:
        cli("benchmark_gold.py", "generate", project, project / f"inputs/{metric}.json", "--metric", metric)
        result = cli("benchmark_gold.py", "validate", project, "--metric", metric)
        assert result["status"] == "validated"
    replay = cli("harness.py", "replay", project, "--output", project / "runs")
    assert replay["business"]["status"] == "passed"
    assert replay["candidate_relation"]["reference_b"] is True
    verified = cli("harness.py", "verify", replay["run"])
    assert not verified.get("errors"), verified
    reported = cli("harness.py", "report", replay["run"])
    assert Path(reported["path"]).is_file()
    # B replay succeeds while catalogs are merely validated; packaging is optional.
    assert read_json(project / "benchmark_gold/manifest.json")["metrics"]["F1"]["status"] == "validated"
    for metric in metrics:
        cli("benchmark_gold.py", "freeze", project, "--metric", metric)
    gold = metric_gold.MetricGold(project / "benchmark_gold")
    assert gold.manifest["status"] == "draft"
    assert gold.manifest["original_a"] is None
    assert gold.data_interfaces == read_json(project / "data-interfaces.json")
    result = cli("benchmark_gold.py", "export", project, project / "gold.zip", success=False)
    assert "F2" in result.stderr
    assert not (project / "gold.zip").exists()
    app = readiness.config(project)["reference"]
    # A new reference artifact must invalidate authoring until reverified and rebound.
    (Path(app) / "Contents/new.txt").write_text("new build")
    cli("benchmark_gold.py", "check", project, success=False)
    cli("harness.py", "replay", project, success=False)


def test_gold_scope_uses_included_features_and_workflows(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    binding = read_json(project / "benchmark_gold/manifest.json")["project_binding"]
    assert binding["scope"] == {"feature_ids": ["body"], "workflow_ids": ["body"]}


@pytest.mark.parametrize("metric,minimum", [("F1", 9), ("F2", 4), ("D1", 70), ("D3", 70)])
def test_scope_applies_upstream_minimums(metric, minimum):
    caps = {f"feature{i}": {"kind": "feature", "metrics": ["F1"]} for i in range(10)}
    caps.update({f"flow{i}": {"kind": "workflow", "metrics": ["F2"]} for i in range(5)})
    reason = "Synthetic test fixture with a limited set of independent user operations."
    with pytest.raises(HarnessError, match=metric):
        metric_gold.validate_minimums(
            {**metric_gold.DEFAULT_MINIMUMS, metric: minimum}, reason,
            per_metric_reasons={metric: reason} if metric.startswith("F") else {},
            project_binding={"scope": readiness.gold_scope(caps)}, enforce_floors=True,
        )


def test_single_validated_metric_replays_on_b_without_freeze(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    cli("benchmark_gold.py", "validate", project, "--metric", "F1")
    replay = cli("harness.py", "replay", project)
    assert replay["business"]["status"] == "passed"
    assert replay["candidate_relation"]["reference_b"] is True


def test_external_candidate_and_standalone_package(project, tmp_path):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    cli("benchmark_gold.py", "validate", project, "--metric", "F1")
    cli("harness.py", "gold-check", project)
    reference = Path(readiness.config(project)["reference"])
    candidate = shutil.copytree(reference, tmp_path / "Candidate C.app")
    (candidate / "Contents/build.txt").write_text("candidate")
    args = ["--candidate", candidate, "--case", "F1_CREATE"]
    cli("harness.py", "test", "--project", project, *args, success=False)
    run = cli("harness.py", "test", "--project", project, *args, "--allow-validated")
    assert run["candidate_source"] == "explicit_candidate"
    assert run["candidate_relation"]["reference_b"] is False
    cli("benchmark_gold.py", "freeze", project, "--metric", "F1")
    bundle = tmp_path / "Test Package"
    cli("package_tests.py", project, bundle)
    reference.rename(reference.with_suffix(".unavailable"))
    gold = bundle / "benchmark_gold"
    run = cli(bundle / "run_tests.py", *args)
    assert run["business"]["status"] == "passed"
    assert Path(run["run"]).parent == bundle / "results"
    assert (Path(run["run"]) / "report.html").is_file()
    entry = bundle / "scripts/harness.py"
    assert cli(entry, "verify", run["run"])["integrity"] == "ok"
    cli("harness.py", "blackbox", "plan", "--gold", gold, "--inspect-draft")
    results = bundle / "candidate.json"
    cli("harness.py", "blackbox", "run", "--gold", gold, *args, "--output", bundle / "runs",
        "--results", results)
    assert read_json(results)["business"]["status"] == "passed"


def test_original_plan_status_and_diagnostic_run_are_reused_on_b(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    app = readiness.config(project)["reference"]
    planned = cli("benchmark_gold.py", "plan", project, "--metric", "F1", "--reference", app)
    assert planned["status"] == "planned"
    assert planned["default_minimums"]["F1"] == 250
    assert planned["default_ui_minimum"] == 10
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    status = cli("benchmark_gold.py", "status", project)
    assert status["metrics"]["F1"]["status"] == "draft"
    run = cli("benchmark_gold.py", "run", project, "--metric", "F1", "--inspect-draft")
    assert run["business"]["status"] == "passed"
    # A successful diagnostic run must not grant formal validation status.
    status = cli("benchmark_gold.py", "status", project)
    assert status["metrics"]["F1"]["status"] == "draft"


def test_original_ui_merge_command_preserves_other_checkpoints(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    for check_id, case_id in (("UI_CREATE", "F1_CREATE"), ("UI_CLEAR", "F1_CLEAR")):
        document = project / f"inputs/{check_id}.json"
        write_json(document, {"checks": [{"id": check_id, "case_id": case_id, "metric": "F1",
                                           "ax": "evidence/body.ax.json"}]})
        cli("benchmark_gold.py", "ui-checks", project, document, "--metric", "F1", "--merge")
    assert {c["id"] for c in read_json(project / "benchmark_gold/ui_checks.json")["checks"]} == {"UI_CREATE", "UI_CLEAR"}


def test_original_gold_cli_cannot_switch_reference_or_run_an_external_app(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    result = cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1",
                 "--reference", "/unrelated.app", success=False)
    assert "锁定 B" in result.stderr
    result = cli("benchmark_gold.py", "run", project, "--candidate", "/unrelated.app", success=False)
    assert "unrecognized arguments" in result.stderr


def test_gold_cannot_be_generated_without_lock(project):
    make_inputs(project)
    result = cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1", success=False)
    assert "reference-lock" in result.stderr
    assert not (project / "benchmark_gold/manifest.json").exists()


def test_corrupted_gold_suite_is_detected(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    suite = project / "benchmark_gold/suites/F1/tests/test_program.py"
    suite.write_text(suite.read_text() + "\n# tampered\n")
    with pytest.raises(HarnessError, match="摘要|文件"):
        metric_gold.MetricGold(project / "benchmark_gold")


def test_generate_cannot_silently_rebind_changed_contract(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    (project / "public-contract.md").write_text("new published contract")
    from conftest import refresh_fingerprints
    refresh_fingerprints(project)
    cli("readiness.py", "run-data-checks", project)
    cli("readiness.py", "lock", project)
    failed = cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1", success=False)
    assert "reset-reference" in failed.stderr
    cli("benchmark_gold.py", "reset-reference", project, "--reason", "changed public contract")
    assert read_json(project / "benchmark_gold/manifest.json")["metrics"]["F1"]["status"] == "draft"


def test_default_s1_does_not_claim_canvas_content_coverage():
    snapshot = {"roots": [{"role": "AXWindow", "title": "Document", "children": [
        {"role": "AXGroup", "title": "Canvas", "value": "body text", "children": []},
        {"role": "AXButton", "title": "Save", "enabled": True, "children": []}]}]}
    extracted = ui_scoring.extract_s1_assertions(snapshot)
    assert "body text" not in json.dumps(extracted)
    assert "Save" in json.dumps(extracted)
