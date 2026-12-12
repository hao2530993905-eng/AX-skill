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

采用原 Skill 新版 `schema_version: 1` 公共格式：`interface_version`、`entrypoints`、`response_envelope`、`settings_keys`、`format_enums` 与逐方法 `interfaces`。直接复用原校验器；本 Skill 另外保留 `application`、`persistence`、`entities`，以及方法的 `errors`、`read_source`、`reload_semantics`，用于真实保存读取和关系验收。同一份文件随 Gold 封装，修改后须重新真实验证、锁版并重绑 Gold。

以下只展示一个 CLI 读取入口，不规定所有软件都采用该命令协议。参数和返回类型须精确声明，复杂类型补充公开 schema。应用入口从运行时 app_path 的 Info.plist 发现，APP_EXECUTABLE 是文档占位符。

```json
{
  "schema_version": 1,
  "interface_version": "1.0",
  "application": "ExampleB",
  "persistence_mode": "persistent_storage",
  "persistence": {
    "kind": "document-file",
    "location_resolution": "由 --document 绝对路径指定",
    "read_boundary": "committed-storage",
    "reload_semantics": "每次调用打开指定磁盘文档，排除未保存编辑"
  },
  "entities": {
    "Paragraph": {
      "identity": "document 内稳定 id；顺序由 order 字段表达",
      "fields": {"id": "string", "text": "string", "order": "integer"},
      "references": []
    }
  },
  "entrypoints": [{
    "id": "document-cli", "kind": "cli",
    "invocation": "APP_EXECUTABLE --document PATH --read-json"
  }],
  "response_envelope": {"format": "json", "fields": {"paragraphs": "array"}},
  "settings_keys": {},
  "format_enums": {},
  "interfaces": [{
    "name": "document.read", "category": "read", "entrypoint": "document-cli",
    "invocation": "APP_EXECUTABLE --document PATH --read-json",
    "storage_backed": true,
    "parameters": [{"name": "path", "type": "path", "required": true}],
    "returns": {"type": "object", "fields": {"paragraphs": "array"}},
    "errors": [{"code": "invalid_document", "exit": 1}],
    "read_source": "committed-storage",
    "reload_semantics": "独立调用直接解析已保存文档，不启动 UI、不触发自动保存"
  }]
}
```

有关系时，实体 `references` 声明 `field`、`target_entity`、`target_field` 和 `semantics`。不能给文档中不存在的关系补一份假模型。列全已公开的数据读/写/设置/导入/导出方法，不为 schema 虚构方法；设置键、默认值和格式枚举按实际实现填写。额外界面实时状态/控制入口在公开调用说明中完整列明，标记 `live-state`，不能冒充持久化 `read` 方法。

旧的 `contract_version` + 入口 `interfaces` + `methods` 格式须显式迁移为新版并重新验证；不要只改版本号或复用旧回执。历史 Gold 的加载兼容由原引擎保留。纯无持久化业务数据的软件可按原格式声明 `not_applicable: true`、具体 `not_applicable_reason`、空 `interfaces`；不能同时声明持久化能力或纳入 D1/D3。

## 能力清单

```json
{
  "schema_version": 1,
  "capabilities": [{
    "id": "edit_body",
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

## 验证记录

先完成上述文件并执行 `readiness.py inspect PROJECT`，把完整输出作为 `fingerprints`，然后实际执行验证。证据项的 `sha256` 必须是保存文件的实际 SHA-256。下例只展示单个检查的形状，真实记录需满足全部目标及能力覆盖。

```json
{
  "schema_version": 1,
  "fingerprints": {
    "reference_b": {"app_sha256": "实际摘要", "bundle_id": "实际标识", "executable_sha256": "实际摘要"},
    "source_sha256": "实际摘要",
    "contracts_sha256": {"各登记文件的实际相对路径": "实际摘要"}
  },
  "checks": [{
    "id": "body_disk_read",
    "kind": "data_read",
    "status": "passed",
    "command": "实际执行的调用及隔离输入说明",
    "capabilities": ["edit_body"],
    "targets": ["data:document.read"],
    "expected": {"paragraphs": [{"text": "测试正文 Ω", "order": 0}]},
    "actual": {"paragraphs": [{"text": "测试正文 Ω", "order": 0}]},
    "evidence": [{"path": "evidence/body-disk-read.json", "sha256": "该文件的实际摘要"}]
  }]
}
```

`kind` 支持 `ax_actions/data_read/save_reopen/regression/ui_feedback`。每个有动作或操作的 AX 控件须由 `ax_actions` 覆盖目标 `ax:state.id`；每个 committed-storage 读取方法须有 `data_read` 覆盖目标 `data:method.name`。一个检查可覆盖多个能力，但目标种类必须正确。

每个纳入能力都须有 regression；UI 能力还需 ax_actions；持久化能力需 save_reopen；D1/D3 需 data_read；U1 需 ui_feedback。`save_reopen` 与 regression 等检查可以无 targets，但必须有真实操作证据和业务结果，不能只有 `actual: true` 的自我声明。
