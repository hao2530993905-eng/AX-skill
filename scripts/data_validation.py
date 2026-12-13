"""Run public read calls against the registered B and verify persisted business records."""
from __future__ import annotations

import json
import math
import plistlib
import subprocess
import sys
from pathlib import Path

from benchmark_harness.core import digest, read_json, require, sha256, write_json
from contracts import local_file, text

RESULTS = "testability/data-results.json"


def strict_json(raw_text):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, f"JSON 包含重复键：{key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"JSON 包含非有限数值：{value}")

    return json.loads(raw_text, object_pairs_hook=pairs, parse_constant=invalid)


def json_value(value):
    if isinstance(value, dict):
        require(all(isinstance(key, str) for key in value), "数据对象的键必须是文字")
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    require(value is None or type(value) in {str, int, float, bool}, f"无法比较的数据类型：{type(value).__name__}")
    require(not isinstance(value, float) or math.isfinite(value), "数据包含非有限数值")
    return value


def canonical(value):
    return json.dumps(json_value(value), ensure_ascii=False, sort_keys=True, allow_nan=False)


def select(value, path):
    require(isinstance(path, list), "select 必须是路径分量数组")
    for part in path:
        require(isinstance(part, str) or type(part) is int, "路径分量必须是文字或整数")
        if isinstance(value, dict):
            require(isinstance(part, str) and part in value, f"缺少字段：{part}")
        else:
            require(isinstance(value, list) and type(part) is int and 0 <= part < len(value), f"无效数组路径：{part}")
        value = value[part]
    return value


def compare(rule, actual, expected):
    mode = rule.get("mode", "ordered")
    require(mode in {"ordered", "bag", "set"}, "equal.mode 无效")
    if mode == "ordered":
        return canonical(actual) == canonical(expected)
    require(isinstance(actual, list) and isinstance(expected, list), "bag/set 比较需要数组")
    left, right = [canonical(item) for item in actual], [canonical(item) for item in expected]
    return sorted(left) == sorted(right) if mode == "bag" else set(left) == set(right)


def strings(values):
    return isinstance(values, list) and values and all(text(value) for value in values)


def validate_entity_model(contract):
    model = contract.get("entity_model")
    require(isinstance(model, dict), "持久化业务数据须登记 entity_model")
    require(set(model) <= {"entities", "evidence"}, "entity_model 含未知字段")
    entities = model.get("entities")
    require(isinstance(entities, dict) and entities and all(text(key) for key in entities),
            "entity_model.entities 须为非空的具名实体")
    for key, item in entities.items():
        require(isinstance(item, dict) and set(item) <= {"description", "keys", "fields", "references"},
                f"实体 {key} 字段无效")
        require(strings(item.get("keys")) and strings(item.get("fields")), f"实体 {key} 须登记 keys 与 fields")
        require(set(item["keys"]) <= set(item["fields"]), f"实体 {key} 的 keys 须包含在 fields 中")
        if "description" in item:
            require(text(item["description"]), f"实体 {key} 的 description 不能为空")
        references = item.get("references", {})
        require(isinstance(references, dict)
                and all(isinstance(value, str) and "." in value for value in references.values())
                and set(references) <= set(item["fields"]), f"实体 {key} 的 references 须为本实体字段到 表.字段 的映射")
    for key, item in entities.items():
        for target in item.get("references", {}).values():
            other, field = target.rsplit(".", 1)
            require(other in entities and field in entities[other]["fields"], f"实体 {key} 的关系目标无效：{target}")
    return entities


def read_command(root, app, item, adapters):
    command = item.get("command")
    require(strings(command), f"{item['id']} 须登记公开查询的 command 参数数组")
    if "adapter" in item:
        adapter = local_file(root, item["adapter"])
        require(adapter.suffix == ".py" and "{app}" in command, "公开 API 适配器须为项目内 Python 文件并接收 {app}")
        adapters[item["adapter"]] = sha256(adapter)
        argv = [sys.executable, "-B", str(adapter), *command]
    else:
        require(command[0] == "{executable}", "CLI 查询须通过登记 B 的 {executable} 运行")
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        executable = (app / "Contents/MacOS" / info["CFBundleExecutable"]).resolve()
        require(executable.is_relative_to(app) and executable.is_file(), "B 的可执行文件无效")
        argv = [str(executable), *command[1:]]
    return [arg.replace("{app}", str(app)).replace("{project}", str(root)) for arg in argv]


def check_response(method, response):
    returns = method["returns"]
    kind = returns["type"].lower()
    name = method["name"]
    if kind == "array":
        require(isinstance(response, list), f"{name} 的声明返回类型为 array")
    elif kind == "object":
        require(isinstance(response, dict), f"{name} 的声明返回类型为 object")
    if returns.get("fields") and kind in {"object", "array"}:
        for record in response if kind == "array" else [response]:
            require(isinstance(record, dict) and set(returns["fields"]) <= record.keys(),
                    f"{name} 的实际业务字段与 returns.fields 声明不符")


def check_records(entities, rows):
    for name, model in entities.items():
        records = rows[name]
        require(records, f"{name} 缺少实测业务记录")
        for record in records:
            require(isinstance(record, dict) and set(model["fields"]) <= record.keys(),
                    f"{name} 查询结果缺少业务字段或记录")
            require(all(record[key] is not None for key in model["keys"]), f"{name} 缺少定位记录的键值")
    for name, model in entities.items():
        for field, target in model.get("references", {}).items():
            other, key = target.rsplit(".", 1)
            values = {canonical(row[key]) for row in rows[other] if row[key] is not None}
            links = set()
            for row in rows[name]:
                value = row[field]
                if value is not None:
                    links.update(canonical(v) for v in (value if isinstance(value, list) else [value]))
            require(links and links <= values, f"{name}.{field} 缺少有效的实测关系或引用目标 {target}")


def check_reads(root, app, contract, report, checks, *, execute):
    """Only the explicit run-data-checks command may invoke the application."""
    entities = validate_entity_model(report)
    adapters, commands = {}, {}
    methods = {f"data:{m['name']}": m for m in contract["interfaces"] if m["category"] == "read"}
    for item in checks:
        cid = item["id"]
        require(len(item["targets"]) == 1 and item["targets"][0] in methods, f"{cid} 须对应一个公开读取方法")
        require("expected" in item, f"{cid} 缺少已保存样本的预期")
        commands[cid] = read_command(root, Path(app).resolve(), item, adapters)
    signature = digest([report["fingerprints"], entities, checks, adapters])
    if execute:
        outputs = {}
        for cid, argv in commands.items():
            result = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=60)
            require(result.returncode == 0, f"{cid} 查询退出码 {result.returncode}，请检查 B 的公开入口和输入")
            outputs[cid] = result.stdout
    else:
        require((root / RESULTS).is_file(), "请执行 readiness.py run-data-checks 采集 B 的实际查询结果")
        saved = read_json(local_file(root, RESULTS))
        require(saved.get("signature") == signature, "数据验证锁版已失效，请重新执行 run-data-checks")
        outputs = saved["stdout"]
        require(isinstance(outputs, dict) and outputs.keys() == commands.keys(), "数据查询结果与检查清单不符")
    rows = {name: [] for name in entities}
    envelope = contract["response_envelope"]
    for item in checks:
        cid = item["id"]
        response = strict_json(outputs[cid])
        if "adapter" not in item:
            if envelope.get("ok_field"):
                require(select(response, [envelope["ok_field"]]) is True, f"{cid} 接口返回失败")
            if envelope.get("data_field"):
                response = select(response, [envelope["data_field"]])
        check_response(methods[item["targets"][0]], response)
        actual = select(response, item.get("select", []))
        require(compare(item, actual, item["expected"]), f"{cid} 实测结果与已保存样本不一致")
        if "entity" in item:
            name = item["entity"]
            require(name in entities, f"{cid} 未登记业务实体 {name}")
            records = actual if isinstance(actual, list) else [actual]
            require(records, f"{cid} 缺少实测业务记录")
            rows[name].extend(records)
    check_records(entities, rows)
    if execute:
        write_json(root / RESULTS, {"signature": signature, "stdout": outputs})
    return {"entities": sorted(entities), "evidence": {**adapters, RESULTS: sha256(root / RESULTS)}}
