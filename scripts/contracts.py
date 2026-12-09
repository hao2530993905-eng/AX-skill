"""Public-contract checks, independent of any application implementation."""
from __future__ import annotations

import json
from pathlib import Path

from benchmark_harness.core import require


def text(value):
    return isinstance(value, str) and bool(value.strip())


def same_json(left, right):
    return json.dumps(left, sort_keys=True, ensure_ascii=False) == json.dumps(right, sort_keys=True, ensure_ascii=False)


def local_file(root, value):
    require(text(value) and not Path(value).is_absolute(), "证据须为项目内相对路径")
    root = Path(root).resolve()
    path = (root / value).resolve()
    require(path.is_relative_to(root) and path.is_file(), f"证据不存在或越界：{value}")
    require(path.stat().st_size > 0, f"证据为空：{value}")
    return path


def ax_nodes(snapshot):
    require(isinstance(snapshot, dict), "AX 快照须为对象")
    require(not snapshot.get("truncated"), "AX 快照已截断，须提高采集上限或限定业务分区重新采集")
    roots = snapshot.get("roots")
    if roots is None:
        roots = [snapshot["root"]] if isinstance(snapshot.get("root"), dict) else []
    require(isinstance(roots, list) and roots, "AX 快照没有有效根节点")
    result = []

    def walk(node, ancestors):
        require(isinstance(node, dict), "AX 节点须为对象")
        require(text(node.get("role")), "AX 节点缺少 role")
        require(isinstance(node.get("children", []), list), "AX children 须为数组")
        result.append((node, ancestors))
        for child in node.get("children", []):
            walk(child, [*ancestors, node])

    for root in roots:
        walk(root, [])
    return result


def name(node):
    return node.get("title") or node.get("description") or ""


def validate_selector(selector):
    require(isinstance(selector, dict) and text(selector.get("role")), "selector 须有公开 AX role")
    require(set(selector) <= {"role", "name", "ancestor"}, "selector 仅允许 role/name/ancestor，不能固定路径或私有标识")
    if "name" in selector:
        require(text(selector["name"]), "selector.name 须非空")
    if "ancestor" in selector:
        validate_selector(selector["ancestor"])


def matches(node, ancestors, selector):
    if node.get("role") != selector["role"]:
        return False
    if "name" in selector and name(node) != selector["name"]:
        return False
    parent = selector.get("ancestor")
    return not parent or any(matches(item, ancestors[:i], parent) for i, item in enumerate(ancestors))


def check_ax(document, project):
    require(document.get("schema_version") == 1 and text(document.get("contract_version")), "AX 契约版本无效")
    states = document.get("states")
    require(isinstance(states, list) and states, "AX 契约须列出实际业务 states")
    states_seen, targets, evidence = set(), set(), set()
    for state in states:
        sid = state.get("id")
        require(text(sid) and sid not in states_seen, "AX state.id 缺失或重复")
        states_seen.add(sid)
        require(text(state.get("reach")), f"{sid} 须说明真实到达步骤 reach")
        path = local_file(project, state.get("snapshot"))
        evidence.add(str(path.relative_to(Path(project).resolve())))
        nodes = ax_nodes(json.loads(path.read_text()))
        controls = state.get("controls")
        require(isinstance(controls, list) and controls, f"{sid} 须包含业务控件 controls")
        seen = set()
        for control in controls:
            cid = control.get("id")
            require(text(cid) and cid not in seen, f"{sid} 控件 id 缺失或重复")
            seen.add(cid)
            selector = control.get("selector")
            validate_selector(selector)
            found = [n for n, ancestors in nodes if matches(n, ancestors, selector)]
            count = control.get("count", 1)
            require(type(count) is int and count > 0 and len(found) == count,
                    f"{sid}.{cid} 匹配数错误：期望 {count}，实际 {len(found)}")
            attrs = control.get("attributes", {})
            required = control.get("required_attributes", [])
            actions = control.get("actions", [])
            operations = control.get("operations", [])
            require(isinstance(attrs, dict) and isinstance(required, list), f"{sid}.{cid} 属性格式无效")
            require(isinstance(actions, list) and all(text(a) for a in actions), "actions 须为实际 AX 动作数组")
            require(isinstance(operations, list) and all(text(a) for a in operations), "operations 须为公开交互说明数组")
            for node in found:
                require(not node.get("attribute_errors") and not node.get("children_error"),
                        f"{sid}.{cid} AX 属性读取出错，须核实后重新采集")
                require(all(key in node for key in required), f"{sid}.{cid} 缺少必读状态")
                require(all(key in node and same_json(node[key], value) for key, value in attrs.items()),
                        f"{sid}.{cid} 状态或内容与契约不符")
                require(set(actions) <= set(node.get("actions", [])), f"{sid}.{cid} 未暴露契约声明的 AX 动作")
            if actions or operations:
                targets.add(f"ax:{sid}.{cid}")
    return {"states": len(states), "action_targets": sorted(targets), "evidence": sorted(evidence)}


def check_data(document):
    require(document.get("schema_version") == 1 and text(document.get("contract_version")), "数据契约版本无效")
    require(text(document.get("application")), "数据契约缺少 application")
    persistence = document.get("persistence")
    require(isinstance(persistence, dict), "persistence 须为对象")
    for field in ("kind", "location_resolution", "reload_semantics"):
        require(text(persistence.get(field)), f"persistence 缺少 {field}")
    require(persistence.get("read_boundary") == "committed-storage", "正式数据接口须明确 committed-storage 读取边界")
    entities = document.get("entities")
    require(isinstance(entities, dict) and entities, "须声明真实业务 entities")
    for entity, model in entities.items():
        require(text(entity) and isinstance(model, dict), "业务实体无效")
        fields = model.get("fields")
        require(isinstance(fields, dict) and fields and all(text(k) and text(v) for k, v in fields.items()),
                f"{entity} 须声明字段名称与类型")
        require(text(model.get("identity")), f"{entity} 须说明实体定位语义 identity")
        references = model.get("references", [])
        require(isinstance(references, list), "references 须为数组")
        for ref in references:
            require(isinstance(ref, dict) and ref.get("field") in fields, f"{entity} 关系字段无效")
            target = entities.get(ref.get("target_entity"), {})
            require(ref.get("target_field") in target.get("fields", {}) and text(ref.get("semantics")),
                    f"{entity} 关系目标或语义无效")
    interfaces = document.get("interfaces")
    require(isinstance(interfaces, list) and interfaces, "须列出公开调用入口 interfaces")
    seen = set()
    for item in interfaces:
        require(text(item.get("name")) and item["name"] not in seen and text(item.get("entry")), "公开入口名称、调用方式缺失或重复")
        seen.add(item["name"])
        require(isinstance(item.get("parameters"), dict) and isinstance(item.get("returns"), dict), "入口须声明参数及返回值")
    methods = document.get("methods")
    require(isinstance(methods, list) and methods, "须声明 methods")
    seen, reads = set(), []
    for method in methods:
        mid = method.get("name")
        require(text(mid) and mid not in seen, "method.name 缺失或重复")
        seen.add(mid)
        require(method.get("interface") in {i["name"] for i in interfaces}, f"{mid} 的 interface 不存在")
        require(isinstance(method.get("parameters"), dict) and isinstance(method.get("returns"), dict), f"{mid} 缺少字段类型契约")
        require(isinstance(method.get("errors"), list), f"{mid} 须明确 errors（可为空）")
        require(method.get("read_source") in {"committed-storage", "live-state", "not-a-read"}, f"{mid} 须明确 read_source")
        if method["read_source"] == "committed-storage":
            require(text(method.get("reload_semantics")), f"{mid} 须说明强制从存储读取的方法")
            reads.append(f"data:{mid}")
    require(reads, "至少须有一个可读取真实持久化内容的公开方法")
    return {"entities": sorted(entities), "read_targets": sorted(reads)}
