import copy
import json
from pathlib import Path

import pytest

from ax_audit import audit
from benchmark_harness.core import HarnessError, read_json, write_json
from contracts import ax_nodes, check_ax, check_data, matches, same_json
from data_validation import validate_entity_model


def test_unknown_named_action_is_not_treated_as_missing_function():
    result = audit({"roots": [{"role": "AXUnknown", "title": "Insert", "actions": ["AXPress"], "children": []}]})
    assert [f["risk"] for f in result["findings"]] == ["ambiguous_interactive_role"]
    assert result["findings"][0]["name"] == "Insert"
    assert result["findings"][0]["actions"] == ["AXPress"]


def test_container_content_counts_as_readable():
    result = audit({"roots": [{"role": "AXGroup", "value": "正文", "children": []}]})
    assert result["readable_values"] == 1


def test_truncation_is_rejected():
    with pytest.raises(HarnessError, match="截断"):
        ax_nodes({"truncated": True, "roots": [{"role": "AXWindow"}]})


def test_ancestor_disambiguates_equal_names():
    snapshot = {"roots": [{"role": "AXGroup", "title": "A", "children": [
        {"role": "AXButton", "title": "Add"}]}, {"role": "AXGroup", "title": "B", "children": [
        {"role": "AXButton", "title": "Add"}]}]}
    selected = [n for n, a in ax_nodes(snapshot) if matches(n, a, {"role": "AXButton", "name": "Add",
                                                                  "ancestor": {"role": "AXGroup", "name": "B"}})]
    assert len(selected) == 1


def test_boolean_and_number_are_distinct():
    assert not same_json(True, 1)
    assert not same_json({"value": 1.0}, {"value": 1})


def test_ax_contract_checks_real_snapshot_value_and_actions(project):
    doc = read_json(project / "contracts/ax-contract.json")
    assert check_ax(doc, project)["action_targets"] == ["ax:saved.body"]
    doc["states"][0]["controls"][0]["actions"] = ["AXShowMenu"]
    with pytest.raises(HarnessError, match="动作"):
        check_ax(doc, project)


def test_ax_contract_rejects_ambiguous_selector(project):
    path = project / "evidence/body.ax.json"
    doc = read_json(path)
    children = doc["roots"][0]["children"][0]["children"]
    children.append(copy.deepcopy(children[0]))
    write_json(path, doc)
    with pytest.raises(HarnessError, match="匹配数"):
        check_ax(read_json(project / "contracts/ax-contract.json"), project)


def test_live_cache_is_insufficient_for_data_contract(project):
    doc = read_json(project / "data-interfaces.json")
    doc["interfaces"][0]["storage_backed"] = False
    with pytest.raises(HarnessError, match="持久化"):
        check_data(doc)


def test_invalid_relationship_target_rejected(project):
    doc = read_json(project / "testability/verification.json")
    doc["entity_model"]["entities"]["Record"]["references"] = {"text": "Missing.id"}
    with pytest.raises(HarnessError, match="关系"):
        validate_entity_model(doc)


def test_original_public_interface_example_is_accepted():
    spec = Path(__file__).resolve().parents[1] / "references/benchmark-gold-spec.md"
    example = spec.read_text().split("## 公开数据接口契约")[1].split("```json")[1].split("```")[0]
    assert check_data(json.loads(example))["read_targets"] == ["data:list_items"]
