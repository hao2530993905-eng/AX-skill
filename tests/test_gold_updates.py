"""New upstream gates and UI capture using synthetic tool fixtures, not app Gold."""
import copy

import pytest

import visual_diff
from benchmark_harness.core import HarnessError, read_json, sha256, write_json
from benchmark_harness.metric_gold import MetricGold, analyze_test_node
from contracts import check_data
from test_gold_workflow import cli, make_inputs


def make_ui_input(project):
    assets = project / "inputs/UI"
    assets.mkdir(parents=True, exist_ok=True)
    image = assets / "window.png"
    visual_diff.write_png(image, 32, 24, [
        [(x * 7, y * 9, 100) for x in range(32)] for y in range(24)
    ])
    source = assets / "test_view.py"
    source.write_text('''import json
from pathlib import Path

def test_static_capture(capture_ui_checkpoint):
    # Synthetic AX/PNG test data validates the collector, not an application's UI.
    assets = Path(__file__).resolve().parents[1] / 'fixtures'
    snapshot = json.loads((assets / 'body.ax.json').read_text())
    capture_ui_checkpoint('UI_STATIC_CP', ax_snapshot=snapshot,
                          screenshots=[str(assets / 'window.png')])
''')
    document = {
        "cases": [{"id": "UI_STATIC", "goal": "synthetic static collector verification",
                   "preconditions": ["synthetic tool fixture only"], "steps": ["capture fixture assets"],
                   "checks": [{"claim": "collector preserves reference assets", "expected": "fixture assets"}],
                   "test": "tests/test_view.py::test_static_capture"}],
        "files": {"tests/test_view.py": str(source.relative_to(project)),
                  "fixtures/body.ax.json": "evidence/body.ax.json",
                  "fixtures/window.png": str(image.relative_to(project))},
        "minimums": {"UI": 1},
        "minimums_per_metric_reasons": {
            "UI": "One synthetic collector smoke case; not a target application's UI benchmark."},
    }
    path = project / "inputs/UI.json"
    write_json(path, document)
    return path


def test_ui_capture_replay_and_freeze_independent_of_business_minimums(project):
    make_inputs(project)
    ui_input = make_ui_input(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    cli("benchmark_gold.py", "validate", project, "--metric", "F1")
    cli("benchmark_gold.py", "freeze", project, "--metric", "F1")
    cli("benchmark_gold.py", "generate", project, ui_input, "--metric", "UI")
    cli("benchmark_gold.py", "validate", project, "--metric", "UI")
    gold = MetricGold(project / "benchmark_gold")
    assert gold.manifest["metrics"]["F1"]["status"] == "frozen"
    assert gold.manifest["metrics"]["UI"]["status"] == "validated"
    assert gold.ui_checks["checks"][0]["metric"] == "UI"
    assert gold.ui_checks["checks"][0]["u1"]["status"] == "not_applicable"
    assert (gold.path / "evidence/UI_suite/UI_STATIC/pytest.log").is_file()
    assert (gold.path / "evidence/ui/UI_STATIC_CP").is_dir()
    assert gold.data_interfaces == read_json(project / "data-interfaces.json")
    assert gold.manifest["data_interfaces"]["sha256"] == sha256(project / "data-interfaces.json")
    run = cli("harness.py", "replay", project, "--metric", "UI")
    assert run["business"]["status"] == "not_evaluated"
    assert run["ui_suite"]["status"] == "passed"
    assert run["candidate_relation"]["reference_b"] is True
    assert not cli("harness.py", "verify", run["run"]).get("errors")
    cli("benchmark_gold.py", "freeze", project, "--metric", "UI")
    cli("benchmark_gold.py", "check", project, "--metric", "UI")


def test_business_cannot_capture_ui_and_cli_cannot_claim_gui_workflow(project):
    make_inputs(project)
    cli("readiness.py", "lock", project)
    cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1")
    result = cli("benchmark_gold.py", "generate", project, project / "inputs/F2.json", "--metric", "F2", success=False)
    assert "GUI" in result.stderr
    source = project / "inputs/F1/test_program.py"
    source.write_text('''def test_create(capture_ui_checkpoint):
    capture_ui_checkpoint('BAD_BUSINESS_CAPTURE', ax_snapshot={'roots': []})

def test_clear():
    assert 1 + 1 == 2
''')
    result = cli("benchmark_gold.py", "generate", project, project / "inputs/F1.json", "--metric", "F1", success=False)
    assert "capture_ui_checkpoint" in result.stderr


def test_single_ax_query_rejected_and_polling_supported(tmp_path):
    path = tmp_path / "test_ax.py"
    path.write_text('''def test_body(ax):
    nodes = ax.find(role='text_area', name='Body')
    assert nodes
''')
    with pytest.raises(HarnessError, match="轮询"):
        analyze_test_node(tmp_path, "test_ax.py::test_body", metric="F1")
    path.write_text('''from benchmark_harness.testkit import wait_until
def test_body(ax):
    wait_until(lambda: ax.find(role='text_area', name='Body'), desc='body visible')
''')
    analyze_test_node(tmp_path, "test_ax.py::test_body", metric="F1")


def test_new_contract_requires_exact_entrypoint_and_preserves_relationship_validation(project):
    document = read_json(project / "data-interfaces.json")
    assert check_data(document)["read_targets"] == ["data:record.read"]
    invalid = copy.deepcopy(document)
    invalid["interfaces"][0]["entrypoint"] = "missing"
    with pytest.raises(HarnessError, match="entrypoint"):
        check_data(invalid)
    invalid = copy.deepcopy(document)
    invalid["interfaces"][0]["returns"]["fields"] = {}
    with pytest.raises(HarnessError, match="returns.fields"):
        check_data(invalid)
