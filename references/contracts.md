# 项目文件格式

这些文件由执行模型依据目标 B 的实际探测与验证填写。下面是格式示例，不是目标软件的现成证据。源码根目录的 README 和数据契约应与工作目录副本一致。

```text
<project>/
  .ax-skill/project.json           # init 生成；已有 B 的路径与源码输入
  .ax-skill/reference-lock.json    # lock 生成；不可手工伪造
  contracts/ax-contract.json
  data-interfaces.json
  public-contract.md              # 公开调用说明、AX 规则与版本要求
  testability/inventory.json
  testability/verification.json
  testability/data-results.json   # run-data-checks 采集的公开查询结果
  evidence/                      # 真实 AX、PNG、命令、返回值、保存及回归证据
  inputs/                        # Gold 定义与套件源码
  benchmark_gold/                # 工具生成；冻结后不可手改
```

## AX 契约

`selector` 使用原生 AX 角色，支持 `role`、`name` 和递归 `ancestor`。名称按 AXTitle 优先、其次 AXDescription 解析。`count` 默认 1；多重同名目标需以业务分区区分。`required_attributes` 检查可读性，`attributes` 检查此状态的精确值（严格区分布尔和数字）。`actions` 声明真实 AX 动作，`operations` 描述需要实测的键盘/鼠标等公开交互。

```json
{
  "schema_version": 1,
  "contract_version": "1.0",
  "states": [{
    "id": "document_saved",
    "reach": "隔离启动，输入约定样本文字并保存",
    "snapshot": "evidence/document_saved.ax.json",
    "controls": [{
      "id": "body",
      "selector": {"role": "AXTextArea", "name": "正文", "ancestor": {"role": "AXGroup", "name": "文档编辑区"}},
      "required_attributes": ["value", "enabled"],
      "attributes": {"value": "测试正文 Ω", "enabled": true},
      "actions": [],
      "operations": ["聚焦正文，键盘输入，正常保存"]
    }]
  }]
}
```

这是某种实现的契约示例；已有 B 使用其他合理角色时按实际规范化结果定义。动态状态为不同样本另建 state，或仅要求必要属性并由业务测试比较内容，不能把所有动态内容删除。

## 公开数据接口

在 B 项目根目录的 `README.md` 写明公开 CLI/API 调用方式，维护 [`data-interfaces.json` 完整格式与示例](benchmark-gold-spec.md#公开数据接口契约data-interfacesjson)。同步同一版本到工作目录。逐项核对入口、响应结构、设置键、格式枚举，以及全部公开的读、写、设置、导出和导入方法。纯无状态无持久化应用可显式声明 `not_applicable: true`、具体的 `not_applicable_reason` 和空 `interfaces`。

## 能力清单

```json
{
  "schema_version": 1,
  "capabilities": [{
    "id": "edit_body",
    "kind": "feature",
    "description": "编辑正文并保存重开",
    "status": "verified",
    "included": true,
    "persistent": true,
    "interaction": "ui",
    "metrics": ["F1", "D1", "S1", "U1", "U2"]
  }]
}
```

`status` 为 `verified/unverified/unsupported/defect`；纳入项必须 verified。未纳入项 `included: false` 且填写 `reason`，保留调查证据和后续处置。可以加 evidence、issues 等业务信息字段。清单是覆盖范围，不是证明操作已完成的替代物。

每个独立功能和连续工作流各列一项，分别写 `kind: "feature"` 和 `kind: "workflow"`。已纳入项按真实范围写入 `project_binding.scope.feature_ids` 和 `workflow_ids`，不按用例数量推算。旧清单无 kind 时，F2 标记计入工作流，含其他指标的项计入功能。旧 Gold 若提示绑定变化，按 [Gold 流程](benchmark-gold.md) 使用 `reset-reference` 归档后重绑。

## 验证记录

先执行 `readiness.py inspect PROJECT`，把完整输出填入 `testability/verification.json` 的 `fingerprints`。按实体登记定位键、业务字段和对象关系。将每次查询对应的独立样本证据和 SHA-256 写入 `evidence`。下例展示一项有父子关系的业务查询，方法名、字段和能力 ID 按实际项目填写。

```json
{
  "schema_version": 1,
  "fingerprints": {
    "reference_b": {"app_sha256": "实际摘要", "bundle_id": "实际标识", "executable_sha256": "实际摘要"},
    "source_sha256": "实际摘要",
    "contracts_sha256": {"各登记文件的实际相对路径": "实际摘要"}
  },
  "entity_model": {
    "entities": {
      "Record": {
        "keys": ["id"],
        "fields": ["id", "title", "parent_id"],
        "references": {"parent_id": "Record.id"}
      }
    }
  },
  "checks": [{
    "id": "records_saved",
    "kind": "data_read",
    "capabilities": ["edit_body"],
    "targets": ["data:records.list"],
    "command": ["{executable}", "--data-dir", "{project}/samples/saved", "records.list"],
    "entity": "Record",
    "expected": [
      {"id": "p", "title": "项目", "parent_id": null},
      {"id": "c", "title": "测试正文 Ω", "parent_id": "p"}
    ],
    "evidence": [{"path": "evidence/saved-sample.json", "sha256": "样本证据摘要"}]
  }]
}
```

### 公开查询实测

- 每个 `read` 方法至少登记一次 `data_read`，每项指定一个 `data:方法名`。用已保存样本预先确定 `expected`。为每种实体提供含定位键与业务字段的非空记录，为每种关系提供实际引用及对应的目标记录。统计查询可以单独核对。
- CLI 使用参数数组。`{executable}` 解析到登记 B 的主程序，`{project}` 解析到工作目录。JSON 响应按 `response_envelope` 的 `ok_field` 检查成功状态并按 `data_field` 提取数据。可用 `select` 路径数组选取嵌套记录，例如 `["items"]`。
- 脚本 API、IPC 或其他响应格式可在检查项指定 `"adapter": "testability/query.py"` 和 `"command": ["{app}", "records.list", "{project}/samples/saved"]`。审阅适配器的调用、写入和联网行为。工具以 Python 调用该脚本，传入登记 B 的路径和参数。脚本调用 B 的公开入口，核对返回状态，将查询结果以 JSON 输出到 stdout，失败时以非零状态退出。
- 运行 `readiness.py run-data-checks PROJECT`，工具采集实际结果并严格区分 JSON 值类型。默认按顺序比较，可按业务语义设置 `mode` 为 `bag`（无序，保留重复次数）或 `set`（集合）。查询结果与构建、源码、契约、样本证据和查询定义一起绑定。

### 其他检查与覆盖

`ax_actions`、`save_reopen`、`regression`、`ui_feedback` 用 `command` 字符串记录实际操作，提供 `id`、`capabilities`、`status: passed`、`expected`、`actual` 和真实 `evidence`。每个有动作或操作的 AX 控件由 `ax_actions` 覆盖目标 `ax:state.id`。

每个纳入能力都须有 `regression`，UI 能力还需 `ax_actions`，持久化能力需 `save_reopen` 与关联业务实体的 `data_read`，D1/D3 需 `data_read`，U1 需 `ui_feedback`。
