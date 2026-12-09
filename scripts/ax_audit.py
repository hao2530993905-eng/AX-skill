"""Report risks in the supplied AX snapshot; do not infer missing functionality."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter

from contracts import ax_nodes, name


def audit(snapshot):
    nodes = ax_nodes(snapshot)
    findings = []
    for index, (node, ancestors) in enumerate(nodes):
        actions = node.get("actions", [])
        if not name(node) and (actions or node["role"] in {"AXTextField", "AXTextArea", "AXComboBox"}):
            findings.append({"node": index, "role": node["role"], "risk": "unnamed_interactive",
                             "value_present": "value" in node, "actions": actions})
        if node["role"] == "AXUnknown" and actions:
            findings.append({"node": index, "role": node["role"], "risk": "ambiguous_interactive_role",
                             "name": name(node), "actions": actions})
        if node.get("attribute_errors"):
            findings.append({"node": index, "risk": "attribute_read_error", "errors": node["attribute_errors"]})
    return {"node_count": len(nodes), "roles": dict(Counter(n["role"] for n, _ in nodes)),
            "max_depth": max(len(a) for _, a in nodes), "findings": findings,
            "readable_values": sum("value" in n for n, _ in nodes),
            "scope": "仅描述所提供快照；Unknown 不等于无名、无动作或缺少功能。未核查其他状态、未展开内容或数据接口。"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=argparse.FileType(encoding="utf-8"))
    args = parser.parse_args()
    try:
        print(json.dumps(audit(json.load(args.snapshot)), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
