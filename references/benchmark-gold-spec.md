# Gold 用例格式与指标细则

本页直接复用原 Skill 的最新 reference，仅适配 B 接入、文件绑定和命令范围。业务实体与关系的实测步骤见 [机器数据验证](data.md#机器数据验证)。

本页定义 v2 `metric-cases` Benchmark Gold 的唯一目录结构、JSON 契约、去重与失效规则、UI 检查格式与测试工具集；生产流程见 [Benchmark Gold](benchmark-gold.md)，B 回放命令见 [B 回放](benchmark-gold.md#在-b-上回放并交付)，候选 C 评测见[评测与报告](evaluation.md)。完整命令参数与输入 JSON 摘要见 `benchmark_gold.py <子命令> --help`。

## 包结构与 `manifest.json`（Schema v2）

```text
<project>/benchmark_gold/
├── manifest.json                         # schema_version=2, format="metric-cases"
├── data-interfaces.json                  # 公开数据/命令接口契约（新交付锚定导出；历史 Gold 包缺省时向后兼容）
├── metrics/
│   ├── {F1,F2,D1,D3,D4}.json             # 五套独立业务/数据分指标用例目录
│   └── UI.json                           # 独立 UI 套件用例目录（GUI 应用必选，纯 CLI/无头应用可选）
├── suites/
│   ├── {F1,F2,D1,D3,D4}/...              # 各业务指标命名空间下的 pytest 文件与自有 fixture 资源
│   └── UI/                               # 独立 UI 套件 pytest 文件与确定性状态播种 fixtures/
├── ui_checks.json                        # v2 界面基准检查（schema_version=2, format="metric-ui-checks"）
├── validation/
│   ├── {F1,F2,D1,D3,D4}.json             # 最近一次通过的业务指标 reference_b 验证回执
│   └── UI.json                           # 最近一次通过的独立 UI 套件 reference_b 验证回执
└── evidence/
    ├── {F1,F2,D1,D3,D4}/<case_id>/       # 业务指标最近一次通过的验证日志（失败尝试不落盘）
    │   └── pytest.log, command.json, result.json, toolkit-results.json
    ├── UI_suite/<case_id>/               # UI 套件验证日志（使用 UI_suite 而非 UI，在 macOS APFS 大小写不敏感盘上与 evidence/ui/ 彻底隔离）
    │   └── pytest.log, command.json, result.json, toolkit-results.json
    └── ui/<check_id>/                    # ui_checks.json 引用的 reference_b AX JSON 与窗口 PNG
```

- **APFS 大小写安全隔离与包外归档（零膨胀）**：
  - macOS 默认 APFS 为大小写不敏感文件系统：若 `UI` 套件验证日志直接写入 `evidence/UI/` 会与参考资产目录 `evidence/ui/<check_id>/` 碰撞并互相覆盖/清空；因此系统固定将 `UI` 套件执行日志落盘至 **`evidence/UI_suite/<case_id>/`**（`metric_evidence_subdir("UI") == "UI_suite"`），与 **`evidence/ui/<check_id>/`** 物理分离、安全共存。
  - 修订某指标（含 `UI`）时，历史版本归档到 `benchmark_gold/` 之外的 `<project>/replica/gold-history/<metric>/<uuid>/`（`reset-reference` 归档到 `replica/gold-history/reference-reset/<uuid>/`），且 `manifest.json["files"]` 自动排除 `manifest.json`、`.DS_Store`、`.gold.lock`、`__pycache__`、`.pytest_cache` 与任何 `history/` 路径。
  - `validate` 在 `<project>/replica/work/gold-validation/metric-run-<uuid>/` 中执行：失败时不向 `benchmark_gold/evidence/<subdir>/` 写入日志（并清理过期的 `validation/<metric>.json` 与 `evidence/<subdir>/`）；通过时先清空旧 `evidence/<subdir>/`，仅复制本轮通过日志到确定路径。
  - `generate` 会删除该指标旧的 `validation/<metric>.json` 与 `evidence/<subdir>/`；`export` 仅打包 `manifest.json` 与 `manifest["files"]` 所列文件。
- **`manifest.json` 核心字段**：
  - `schema_version: 2`、`format: "metric-cases"`、`gold_id`、`version`（`manifest["version"]` 与 `metrics[m]["version"]` 统一默认 `"v1"`）。
  - `status`：当 `metrics` 中配置了 `UI` 套件时，须全部 6 个通道（`F1`–`D4` + `UI`）均 `frozen` 才为 `"frozen"`、均处于 `validated`/`frozen` 为 `"validated"`；未配置 `UI` 时（CLI/无头或豁免/历史包）按 5 个业务指标判定；否则为 `"draft"`。
  - `created_at`、`updated_at`、`manifest_sha256`（不含 `manifest_sha256` 字段本身的摘要）。
  - `minimums`、`minimums_reason` 与 `minimums_per_metric_reasons`：业务指标默认 `{"F1": 250, "F2": 80, "D1": 150, "D3": 150, "D4": 40}`、安全下限 `{"F1": 10, "F2": 5, "D1": 10, "D3": 10, "D4": 5}`；独立 `UI` 套件默认 `minimums["UI"] = 10`、安全下限 `3`（`generate --metric UI` 时自动纳入或支持 `{"UI": N}` 单独指定）。`minimums` 须包含 5 个业务指标键并可附加 `"UI"` 键，每个值均为 `>= 1` 的整数；偏离业务默认值时**必须提供具体有意义的 `minimums_reason`**（至少 8 个非空白字符，禁止空泛占位词），将 `minimums["UI"]` 压至 `< 10` 时须提供 `minimums_reason` 或 `minimums_per_metric_reasons["UI"]`。在包含 `project_binding` 的复刻项目中，已确认范围包含 `>= 5` 个工作流时禁止将 `F2` 压缩至 `< 5`，包含 `>= 10` 个功能时禁止将 `F1` 压缩至 `< 10`，包含 `>= 5` 个功能时压缩任一指标至安全下限以下（含 `UI < 3`）或将 `D1`/`D3` 压缩至默认值 50%（`< 75`）以下均须提供逐指标 `minimums_per_metric_reasons`。**业务指标与 `UI` 套件的 `minimums` 冻结锁彼此独立**：业务指标冻结后锁定 `F1`–`D4` 的 `minimums`，仍可独立添加/验证/冻结 `UI`；`UI` 冻结后锁定 `minimums["UI"]`，仍可独立调整未冻结的业务 `minimums`。任一指标处于 `frozen` 时锁定全局 `gui_coverage_reason`、`ui_coverage_reason`、`normalization` 与 `u2` 配置。
  - `gui_coverage_reason`（可选）：当 `F1` 套件因软件确以 CLI/无头为主而超过半数为无头用例，或当 GUI 应用的 `D1` 套件因确无 GUI 写入路径而低于 `D1` 真实 GUI 覆盖门槛时，须提供的具体说明。
  - `ui_coverage_reason`（可选）：当 GUI 应用（`F1`/`F2` 包含 GUI 覆盖）在整包 `freeze`/`export` 时确需豁免独立 `UI` 套件（未生成 `metrics/UI.json`）时，须提供的具体非空泛说明（若已提供具体 `gui_coverage_reason` 亦可作为豁免依据；纯 CLI/无头应用无需填写）。
  - `data_interfaces`：包内 `data-interfaces.json` 的路径、SHA-256、`schema_version`、`interface_version`、`interface_count`、`categories` 与状态（历史 Gold 包无此文件时向后兼容加载）。
  - `reference_b`：权威 Ground Truth 参考版 `B` 的身份信息（`app_identity(B)`，含 `path`、`name`、`bundle_id`、`app_sha256`）。
  - `original_a`：保留为 `null` 的格式兼容字段；原软件可供探索参考，不作为测试执行目标。
  - `project_binding`：本 Skill 通过 `.ax-skill` 绑定 B 的构建、源码、契约与验证证据。
  - `role_equivalence`（14 组语义 `ROLE_GROUPS`）、`normalization`（`{"dynamic_text": [], "ignore_identifiers": []}`）、`brand_tokens`（按最长优先排列的 `B` 品牌词列表，供 S1 提取脱敏）。
  - `metrics`：`{M: {"version", "status", "definition_sha256", "suite_files", "case_count"}}`（`M` 取 `F1`/`F2`/`D1`/`D3`/`D4` 及可选 `UI`）；`MetricGold.summary()`、`status`、`plan` 与 `check` 同时返回 `ui_suite` 摘要（`status`、`configured`、`case_count`、`minimum`、`required_for_gui`、`ui_coverage_reason`）。
  - `ui_checks`：`{"path": "ui_checks.json", "sha256", "count", "s1_count", "u1_count", "u2_count", "u2_formula_version": "v1.0-three-metrics", "status": "not_configured" | "configured"}`。
  - `files`：包内全部受控文件的相对路径与 SHA-256 映射。

## 单指标输入 JSON（`generate`）

下例为单条草案示例（未达 `F1` 默认 250 项的冻结门槛，可保存为 `draft` 调试，但不能冻结）。如需调整门槛，可在顶层同时提供 `minimums` 与非空 `minimums_reason`：

```json
{
  "gold_id": "APP_GOLD",
  "version": "v1",
  "references": [
    "可参考的探索记录、软件文档、数据契约或 B 实现说明，仅作参考注释"
  ],
  "files": {
    "tests/test_collections.py": "replica/work/gold-inputs/tests/test_collections.py",
    "fixtures/seed.json": "replica/work/gold-inputs/seed.json"
  },
  "cases": [
    {
      "id": "F1_CREATE_COLLECTION",
      "goal": "创建一个指定名称的分类并能在导航列表中选中它",
      "preconditions": [
        "使用本次用例隔离的空白工作目录启动目标应用"
      ],
      "steps": [
        "打开新建分类入口",
        "输入 Research 并确认创建",
        "在导航列表中选中新建分类"
      ],
      "checks": [
        {
          "claim": "新分类存在、名称与输入一致且处于可选中状态",
          "expected": "Research"
        }
      ],
      "test": "tests/test_collections.py::test_create_collection",
      "timeout": 120
    }
  ]
}
```

- **单指标归属与命名**：
  - `id` 全局唯一，须为稳定的 ASCII 标识符（`[A-Za-z0-9][A-Za-z0-9_.-]*`）。
  - **1 条用例 = 1 个指标 = 1 个未参数化的 pytest 节点**：用例中 `metric` 可省略或须等于当前 `--metric`，严禁出现 `"metrics"` 多标签数组。
  - `test` 格式为 `tests/test_file.py::test_name`（或 `ClassName::test_method`），必须指向单个未参数化函数/方法，并在同指标内唯一；`files` 将项目相对路径复制到 `suites/<metric>/` 下对应相对路径。
- **全局 `semantic_key` 去重与人工复核**：
  - 工具对每条用例的 `preconditions`、`steps`、`checks`（经 `NFKC`、空白折叠、大小写归一）计算 `semantic_key` 并执行跨指标全局去重——**修改 ID、标题、指标标签、`references` 或测试文件名均不能绕过去重**。
  - 静态哈希不能覆盖全部自然语言同义表达，编写者仍须人工复核，避免用替换样本名或机械拆分入口凑数。
- **隔离预算与参考材料**：
  - `timeout` 为单用例有限正数预算（默认 `120` 秒）；每条用例在独立子进程中执行。
  - `references` 为可选参考数组，仅作溯源注释，不作为运行时绑定前提。

## 静态测试卫生与 GUI 覆盖门禁

`benchmark_gold.py generate` 与 `MetricGold` 加载期间均会对每个 pytest 节点与套件执行 AST 静态校验，拦截常见的假通过、竞态与无头凑数缺陷：

- **Decision 1A：业务套件与独立 `UI` 套件硬隔离**：
  - 新建 Gold 在 `benchmark_gold.py generate` 阶段**硬阻断**业务指标（`F1`/`F2`/`D1`/`D3`/`D4`）用例直接或经辅助函数调用 `capture_ui_checkpoint(...)`（同时在生成 `--metric UI` 时复检既有业务套件不含 `capture_ui_checkpoint`）。
  - 独立 `UI` 套件（`--metric UI`）的每条用例**必须**调用 `capture_ui_checkpoint(...)`（直接或经同文件/套件辅助函数），且在 `benchmark_gold.py validate` 阶段**仅 `--metric UI` 开启 `GOLD_CAPTURE_UI_REF=1`** 将捕获写入 `ui_checks.json` 与 `evidence/ui/<check_id>/`。
  - 已构建的历史 v2 Gold（`ui_checks.json` 检查点归属 `F1`/`F2` 等业务指标）在 `MetricGold` 加载、B 回放、`harness.py test`/`blackbox run`/`verify`/`report` 中保持 100% 向后兼容。
- **禁止硬编码 `state_changed=True`**：向 `capture_ui_checkpoint(...)` 传入字面量 `state_changed=True`（或恒真局部常量别名）会被直接拒收，防止绕过 `U1` 真实前后 AX 状态比对；须传入 `before_ax` 与 `ax_snapshot` 由评测引擎比对（或传入基于真实状态比较的动态布尔表达式，或在确属非 AX 可见变化如画布渲染/音频反馈时传入具体非空 `state_change_reason`；显式无变化检查允许传 `state_changed=False`）。
- **禁止无轮询的单次 AX 断言（封堵轮询后单次查询漏洞）**：直接断言单次 `ax.find(...)` / `ax.find_text_elements(...)` / `ax.get(...)` 或同文件单层无内部轮询的 AX 查询 helper（如 `def table_titles(ax): return [n.name for n in ax.find(...)]`），以及在轮询包装外将其赋给变量后直接 `assert`（例如 `nodes = ax.find(...); assert nodes` 或 `titles = table_titles(ax); assert titles`），**即使同一测试函数前方已调用过 `eventually(...)` / `wait_until(...)` / `ax.wait_for(...)` 也会被直接拒收**，彻底杜绝“先轮询 CLI 写盘再单次 `ax.find`”因 UI 刷新延迟触发的假阴性；须改用 `ax.wait_for(...)`（支持 `role`/`name`/`name_contains`/`value`/`enabled`）或 `testkit` 提供的 `wait_until(predicate, *, timeout=8.0, interval=0.25, max_attempts=None, desc="condition", ignore_exceptions=())`（及别名 `eventually` / 含 `sleep` 的 `while` 或 `for` 轮询循环）。
- **`F2`/`F1`/`D1`/`UI` GUI 覆盖门禁、整包 `UI` 门禁与 `D3` 占比提示**：
  - **`F2` 必须操作 GUI 应用**：任何仅通过 `subprocess`/CLI/HTTP/SQLite 而不启动或交互 GUI 应用的 `F2` 用例会被直接拒收；当 `F1` 已包含真实 GUI 启动用例时，`F2` 全部用例均须在真实 GUI 实例中执行。
  - **`UI` 套件必须操作真实 GUI 实例**：当 `F1` 已包含真实 GUI 启动用例（`app_launch > 0`）时，独立 `UI` 套件全部用例均须启动并操作真实 GUI 应用（禁止纯无头脚本伪造 AX/PNG）；整包 `freeze`/`export` 时，GUI 应用必须包含已冻结的独立 `UI` 套件（至少 1 个归属 `UI` 的 `ui_checks.json` 检查点），除非提供具体非空泛的 `ui_coverage_reason`（或 `gui_coverage_reason`）豁免（Decision 2A）。
  - **`F1` 禁止压倒性 CLI/无头化**：若 `F1` 中仅走 CLI/无头的用例占比超过 50%（或 0 条 GUI 用例且存在 CLI 用例），`generate` 会直接阻断，除非顶层提供具体非空泛的 `gui_coverage_reason` 说明应用确以 CLI/无头为主。
  - **`D1` 真实 GUI 写入并重启恢复门禁**：当目标应用已包含 GUI 测试（`F1` 含 `app_launch > 0` 或 `gui > 0`，或 `F2` 含 `gui > 0`）时，**严禁 `D1` 为 100% 纯无头 CLI**，且要求 `D1` 至少包含 `max(1, ceil(total / 4))` 条真实 GUI 写入并重启恢复用例（即至少 1 条，且总用例 `>= 4` 时至少 25% 为 GUI），除非顶层提供具体非空泛的 `gui_coverage_reason` 说明应用确无 GUI 写入路径。
  - **覆盖率透明化与 `D3` 告警**：`MetricGold.summary()`、`benchmark_gold.py status`、`check`、`plan` 与 `validate` 均显式返回 `execution_coverage`（含各指标含 `UI` 的 `gui`、`cli_headless`、`other`、`total`、`gui_ratio`、`cli_ratio` 与 `warnings`）与 `ui_suite`；当 GUI 应用的 `D3` 套件为纯 CLI 或 GUI 占比低于 25% 时，会在 `execution_coverage["D3"]["warnings"]` 中显式给出风险提示。

## 公开数据接口契约（`data-interfaces.json`）

B 在项目根目录维护 `data-interfaces.json`（由 `readiness.py` 与 `benchmark_gold.py` 校验），冻结/导出 Gold 时自动锚定复制到 `benchmark_gold/data-interfaces.json`（历史 Gold 包不含该文件时仍可向后兼容读取与核验）：

```json
{
  "schema_version": 1,
  "interface_version": "1.0",
  "persistence_mode": "persistent_storage",
  "entrypoints": [
    {
      "id": "cli",
      "kind": "cli",
      "invocation": "App.app/Contents/MacOS/App --data-dir <dir> <command>",
      "description": "公开 CLI 读写、设置与导入导出入口"
    }
  ],
  "response_envelope": {
    "format": "json",
    "ok_field": "ok",
    "data_field": "data",
    "error_field": "error",
    "fields": {
      "ok": "boolean",
      "data": "object|array|null",
      "error": "string|object|null"
    }
  },
  "settings_keys": {
    "appearance": {
      "type": "string",
      "enum": ["system", "light", "dark"],
      "default": "system"
    }
  },
  "format_enums": {
    "export_formats": ["bibtex", "ris", "csl-json", "endnote-xml"],
    "import_formats": ["bibtex", "ris", "csl-json"]
  },
  "interfaces": [
    {
      "name": "list_items",
      "category": "read",
      "entrypoint": "cli",
      "invocation": "list-items --format json",
      "storage_backed": true,
      "parameters": [
        {
          "name": "collection_id",
          "type": "string",
          "required": false,
          "default": null
        }
      ],
      "returns": {
        "type": "array",
        "fields": {
          "id": "string",
          "title": "string"
        }
      }
    },
    {
      "name": "set_setting",
      "category": "settings",
      "entrypoint": "cli",
      "invocation": "settings set <key> <value>",
      "parameters": [
        {
          "name": "key",
          "type": "string",
          "required": true,
          "enum": ["appearance"]
        },
        {
          "name": "value",
          "type": "string",
          "required": true
        }
      ],
      "returns": {
        "type": "object",
        "fields": {
          "key": "string",
          "value": "string"
        }
      }
    },
    {
      "name": "export_items",
      "category": "export",
      "entrypoint": "cli",
      "invocation": "export --format <format> --output <path>",
      "parameters": [
        {
          "name": "format",
          "type": "string",
          "required": true,
          "enum_ref": "export_formats"
        },
        {
          "name": "output",
          "type": "path",
          "required": true
        }
      ],
      "returns": {
        "type": "object",
        "fields": {
          "path": "path",
          "count": "integer"
        }
      }
    }
  ],
  "not_applicable": false
}
```

- **必填覆盖要求**：须覆盖全部公开的读（`read`，至少 1 条且 `storage_backed: true`）以及所有写（`write`）、设置（`settings`，此时 `settings_keys` 非空）、导出（`export`）与导入（`import`）方法；`export`/`import` 的格式参数须显式声明 `enum` 或 `enum_ref` 引用 `format_enums`，消除 `appearance` vs `theme`、`endnote-xml` vs `endnote` 等跨实现契约歧义。
- **纯无状态应用豁免**：若目标应用确实不存在任何持久化业务数据，可在 `data-interfaces.json` 中显式声明 `"not_applicable": true`、具体非空泛的 `"not_applicable_reason"` 与 `"interfaces": []`。

### B 的公开接口交付说明

上例展示基础字段。对有持久化业务数据的 B，须在同一份 `data-interfaces.json` 中补充以下四项，沿用 `schema_version: 1`。以项目根目录文件为准，若包内存在旧版契约，在 README 中标明版本差异。以下片段分别举例，按 B 的实际接口填写。

1. **精确的调用入口**。逐个补充 `entrypoints`，保留 `id`、`kind`、`invocation`。CLI 写明主程序或随包工具、相对 `.app` 的路径或动态发现规则、是否必需、GUI 依赖、工作目录、参数传递、输出通道和编码。HTTP、RPC、IPC 等按实际协议写明启动方式、连接地址或发现方法、认证流程、请求和响应格式，勿写入密钥。以下是独立 CLI 的入口示例。

   ```json
   {
     "id": "cli", "kind": "cli", "invocation": "<APP>/Contents/MacOS/wordcraft-cli <subcommand> [arguments]",
     "executable_mode": "companion", "executable_path": "Contents/MacOS/wordcraft-cli",
     "required_for_compatibility": true, "requires_gui": false, "working_directory": "independent",
     "request_transport": "argv", "success_channel": "stdout", "error_channel": "stderr", "encoding": "utf-8"
   }
   ```

2. **多步骤业务流程**。在顶层 `workflows` 数组中按顺序记录 B 的典型连续操作。步骤引用已声明的接口，用 `capture` 提取实际返回的 ID、路径或时间戳，后续步骤用 `${变量名}` 引用，并用 `assertions` 标明预期结果。例如文献管理应用创建后回读条目。

   ```json
   {
     "name": "create-and-read",
     "steps": [
       {"interface": "item.create", "params": {"title": "Example"}, "capture": {"item_key": "$.result.key"}},
       {"interface": "item.get", "params": {"key": "${item_key}"}, "assertions": {"$.result.title": "Example", "$.result.deleted": 0}}
     ]
   }
   ```

3. **兼容性要求**。在顶层 `compatibility` 声明须保持的公开行为。允许内部实现变化，其他 API 不能替代已声明的公开接口。

   ```json
   {
     "mode": "drop-in", "preserve_entrypoints": true, "preserve_protocol": true,
     "preserve_parameters": true, "preserve_response_schema": true, "preserve_error_behavior": true,
     "preserve_persistence_semantics": true, "allow_internal_implementation_changes": true,
     "allow_alternative_public_api_as_replacement": false
   }
   ```

4. **真实样例来源**。在各接口的 `examples` 中记录请求、实际响应和适用的退出码或状态码。仅当样例或流程在 B 的交付构建上实际运行并核实后，才可标记 `verified: true`，同时记录构建摘要 `build_sha256`、验证时间 `verified_at`、样例数据来源 `sample_source` 和实际调用结果。未能采集时，在对应接口或流程标记 `verified: false` 并填写 `reason`。脱敏时保留字段类型和关联关系，禁止编造验证结果。

## F2 连续工作流与 `F1 → F2` 定向失效

`F2` 用例必须设置 `"continuous": true`，且 `steps` 为引用已定义 `F1` 用例的结构化数组：

```json
{
  "continuous": true,
  "steps": [
    {
      "f1_id": "F1_CREATE_COLLECTION",
      "action": "创建本次工作流的 Research 分类"
    },
    {
      "f1_id": "F1_IMPORT_DOCUMENT",
      "action": "将样例文档导入刚创建的 Research 分类"
    },
    {
      "f1_id": "F1_SEARCH_DOCUMENT",
      "action": "搜索刚导入的文档并确认其仍归属于 Research 分类"
    }
  ]
}
```

- **连续性要求**：每条 `F2` 至少组合 **2 个不同的已定义 `F1`**，在同一个 App 实例与连续业务状态中顺序执行，后一步依赖前一步产物；禁止把互相独立的 `F1` 测试重置实例后机械串联，也禁止对 `F1` 单项断言换标签复算。
- **`F1 → F2` 定向失效与摘要绑定**：
  - 当重新 `generate` `F1` 改变了任一条被 `F2` 引用的 `F1` 用例定义时，系统自动将 `F2` 降级为 `draft`、删除 `validation/F2.json` 并清理 `evidence/F2/`；若改动未触及 `F2` 引用的 `F1` 用例，则 `F2` 不失效。
  - `validate` `F2` 时，会在 `validation/F2.json` 中写入 `f1_dependencies_sha256`（由所有被引用的 `F1` 定义按排序计算，加载、校验与冻结时强制核对）与 `f1_definition_sha256`（溯源记录）。
  - 修改 `D1`/`D3`/`D4` 互不牵连，也不使 `F1`/`F2` 失效。

## D1、D3、D4 独立口径

三类数据指标默认最低数量分别为 `D1 >= 150`、`D3 >= 150`、`D4 >= 40`（可配自定义 `minimums` + `minimums_reason`），各自具备独立前置准备、独立 pytest 节点与独立结果文件，严禁混标 F 类或互相多标，也严禁依赖 F1/F2 的执行成功或遗留文件：

- **`D1`（持久化与恢复）**：核对增删改、正常保存重开及适用异常恢复后的真实业务实体、字段、数量与关联关系（界面弹出“成功”提示不算落盘证据）。
- **`D3`（数据完整性与关系）**：校验唯一性约束、引用完整性、删除级联、取消或失败时的原子性，以及无关记录未被误改。
- **`D4`（外部数据传输正确性）**：比较导入、导出、剪贴板、拖放等外部数据传输前后的内容正确性（URL Handler 等非数据传输型外部系统交互归入 `F1`）；数据准备、文件解析与比较方式、通过条件及工具不可用时的上报要求，见 [D4 的指标说明](d4-metric.md)。
- **跨实现数据读取与接口契约**：
  - 生成 `D1`/`D3` 的 Gold 与测试程序时，必须通过软件公开提供的可编程数据访问接口读取已有记录、字段值和对象关系；在 `B` 上实际读取并核实 Gold 预期，测试时调用当前被测 App 的接口对实际数据执行断言（`B` 与 `C` 的底层存储结构可不同，但业务实体口径须一致，实体模型可沿用 [验证记录](contracts.md#验证记录) 定义）。该接口连同全部公开的写/设置/导入/导出入口均须在项目根目录 `data-interfaces.json` 与 `README.md` 精确声明（作为 `B → C` 复刻须一致实现的公开契约，并在冻结导出 Gold 时锚定进 `benchmark_gold/data-interfaces.json`）。
  - **原版 `A` 跨实现抽检边界**：当闭源原版 `A` 本身未提供可编程数据访问接口时，对 `A` 执行可选跨实现抽检（`--candidate "$APP_A"`）在依赖该接口的 `D1`/`D3` 用例上不适用（或仅能以公开导出/文档化工作文件辅助抽检），不影响 `B` 的 Ground Truth 地位与 `B → C` 评测。
  - **`D4` 读取口径**：直接解析真实外部文件、剪贴板或拖放两端内容进行比较；接收端没有独立文件时，按 [D4 的指标说明](d4-metric.md) 通过应用的可编程数据访问接口读取实际接收内容。
- **持久化存储读取边界**：用于数据验证的可编程数据访问接口必须实际查询持久化存储（数据库或磁盘工作文件/文档包等）中的已提交记录、字段值和对象关系，不得仅返回进程内对象、界面状态或 ORM／应用层业务缓存。使用前须确认接口的实际读取路径；对于存在应用层缓存的接口，须使用能够从持久化存储重新加载数据的调用方式，以已提交的落盘数据作为断言依据。数据库引擎或操作系统自身的正常底层缓存不属于此处排除的应用层缓存。

### D1/D3 反“水测试”红线

为防止用纯无头 CLI 或浅层参数报错凑数掩盖真实持久化与数据完整性缺陷，编写与评审 `D1`/`D3` 用例时必须遵守以下硬红线：

- **`D1`（持久化与恢复）红线**：
  - **GUI 应用严禁 100% 纯无头 CLI 假装重启恢复**：必须包含真实 GUI 操作写入 → 退出并重开 App → 核验持久化存储与重启后界面状态的完整闭环（默认受 `D1` GUI 覆盖门禁约束：GUI 应用须至少 1 条且总用例 `>= 4` 时至少 25% 为 GUI 用例）。
  - **必测含重音/变音符号的 Unicode NFC 文本**：必须覆盖带重音或变音符号的 NFC 文本（如 `Café`、`naïve`、`résumé`、`Über` 等），核验写入落盘与重开后仍保持规范 NFC 语义，防止写入阶段偷偷转为 NFD 导致跨实现检索或字节比对失效。
  - **附件持久化必须使用真实二进制文件**：涉及附件、文档或富媒体持久化时，必须使用含合法文件头与二进制负载的真实二进制文件（如真 PDF、真实 PNG/JPEG 图片），**严禁以 `.txt` 冒充 PDF 等富媒体附件**，并在重开后核验文件完整可读与内容一致。
  - **设置持久化须覆盖实际 GUI 切换写入的真实键名**：须通过真实 GUI 控件切换设置项，退出重开后对照 `data-interfaces.json` 中 `settings_keys` 声明的真实键名核验落盘值与界面状态，不得仅靠 CLI 写入孤立键名替代。
- **`D3`（数据完整性与关系）红线**：
  - **严禁仅测无头 CLI 非法参数报错**：CLI 参数格式校验不能充当数据完整性评测的主体，须在 `execution_coverage["D3"]` 关注 GUI 与 CLI 覆盖配比。
  - **须覆盖真实 GUI 取消弹窗 / 中途关闭 / 失败回滚的原子性**：操作对话框、编辑表单或删除确认流程中点击取消、中途关闭或触发失败时，持久化存储与关联表不得残留半写入记录或脏外键。
  - **须覆盖跨实体级联删除与引用完整性、唯一性冲突及无关记录不变性**：删除父级或被引用实体时核验预期级联/解绑行为，唯一性冲突拒绝写入时不破坏既有数据，并显式断言未参与操作的无关记录保持原值不变。

## UI 检查契约（`ui_checks.json`：S1 / U1 / U2）

`benchmark_gold/ui_checks.json` 存放从 **`reference_b`** 采集的界面评分基准（`schema_version: 2`，`format: "metric-ui-checks"`），由独立 `UI` 套件（`--metric UI`，`metrics/UI.json`、`suites/UI/`、`validation/UI.json`、`evidence/UI_suite/<case_id>/`）生产与归属，引用的 AX JSON 与无损窗口 PNG 存放在 `benchmark_gold/evidence/ui/<check_id>/`（历史已构建的 v2 Gold 中归属 `F1`/`F2` 的检查点保持 100% 向后兼容）：

```json
{
  "schema_version": 2,
  "format": "metric-ui-checks",
  "u2": {
    "formula_version": "v1.0-three-metrics",
    "weights": {
      "ssim": 0.35,
      "lpips": 0.35,
      "psnr": 0.3
    },
    "normalization": {
      "ssim": "clip(x,0,1)",
      "lpips": "exp(-x/0.5)",
      "psnr": "clip((x-15)/30,0,1)"
    },
    "calibration_status": "active_constants",
    "scoring_owner": "benchmark_harness.ui_scoring"
  },
  "checks": [
    {
      "id": "UI_CREATE_COLLECTION_CP",
      "case_id": "UI_CREATE_COLLECTION",
      "metric": "UI",
      "label": "新建分类后的主窗口状态",
      "s1": {
        "schema_version": 2,
        "mode": "semantic_v2",
        "status": "applicable",
        "assertions": [
          {
            "selector": {
              "role_group": "window"
            },
            "min_count": 1,
            "attributes": {}
          }
        ],
        "evidence": {
          "ax": "evidence/ui/UI_CREATE_COLLECTION_CP/reference_b.ax.json",
          "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
        }
      },
      "u1": {
        "status": "applicable",
        "window_ms": 2000,
        "observed_response_ms": 180,
        "capture_method": "before_after_ax",
        "before_ax": {
          "path": "evidence/ui/UI_CREATE_COLLECTION_CP/before.ax.json",
          "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
        },
        "state_changed": true
      },
      "u2": {
        "status": "applicable",
        "reference_images": [
          {
            "path": "evidence/ui/UI_CREATE_COLLECTION_CP/window_0.png",
            "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
          }
        ]
      }
    }
  ]
}
```

- **独立 `UI` 套件（`suites/UI/`）标准编写范式**：
  1. **确定性视图状态播种**：优先通过 `data-interfaces.json` 声明的公开 CLI/API 接口或 `suites/UI/fixtures/` 中的确定性样本数据在 `fresh_work_dir` 预置目标界面所需数据状态，避免冗长的前置业务流程耦合并防止非目标业务缺陷导致检查点未到达。
  2. **启动并极简导航**：调用 `pid = launch_app(work_dir=fresh_work_dir)`，通过公开菜单、快捷键或语义控件完成到达目标视图/弹窗的极简导航。
  3. **静态检查点（`S1`/`U2`）或单步交互检查点（`S1`/`U1`/`U2`）**：
     - 静态视图状态检查点：待目标视图稳定（`ax.wait_for(...)` / `wait_until(...)`）后直接采集 `ax_snapshot = dump_ax_snapshot(pid)` 与窗口截图，省略 `before_ax`/`response_ms` 使 `u1` 保持 `not_applicable`。
     - 交互响应检查点（测 `U1`）：先采集 `before_ax = dump_ax_snapshot(pid)` → 执行 **1 步**目标交互并计时 → 用 `wait_until(...)` / `ax.wait_for(...)` 等待反馈稳定并计算 `response_ms` → 采集 `after_ax = dump_ax_snapshot(pid)` 与窗口截图；若变化确属 AX 不可见（如纯画布/音视频渲染），须额外提供具体非空的 `state_change_reason`。
  4. **调用 `capture_ui_checkpoint(...)`**：每个检查点使用全局唯一 `check_id`（严禁跨用例复用同一 `check_id`），用例 ID 推荐采用 `UI_<VIEW_OR_INTERACTION>` 命名。
- **两条采集路径（产物完全一致）**：
  1. **独立 `UI` 套件运行时 fixture 自动采证（推荐）**：在 `suites/UI/` 的 pytest 用例中调用 `capture_ui_checkpoint(check_id, *, ax_snapshot=..., before_ax=..., screenshots=..., response_ms=..., window_ms=None, capture_status="ok", label="", state_changed=None, state_change_reason=None, business_predicates=None)`。**`window_ms` 默认为 `None`**——仅当提供响应时延或状态转换字段（`response_ms`、`before_ax`、`state_changed` 或 `state_change_reason`）时才启用 U1（提供时延/转换字段但省略 `window_ms` 时默认按 `2000` ms 窗口计算；缺少这些字段的静态 S1/U2 检查点保持 `u1.status = "not_applicable"`，避免静态回放误败）。在 `benchmark_gold.py validate --metric UI` 阶段（仅 `--metric UI` 启用 `GOLD_CAPTURE_UI_REF=1`，对象为 `reference_b`），系统拒绝 `capture_status != "ok"` 的残缺采集，自动提取 `S1` `semantic_v2` 断言、复制参考 AX/PNG 到 `evidence/ui/<check_id>/`、合并写入 `ui_checks.json`（`metric: "UI"`）并原子封存 `manifest.json`（同时将 `UI` 用例执行日志落盘至 `evidence/UI_suite/<case_id>/`）；在 `harness.py replay`（锁定 B）或 `harness.py test` / `harness.py blackbox run`（候选 C）阶段，运行采集仅快速落盘 `ax.json`、可选 `before_ax.json`、窗口截图与 `capture.json`（不在单用例超时预算内重复解析 Gold 或内联计算 U2），运行结束时由 `metric_runner` 统一计算权威 `S1`/`U1`/`U2` 汇总写入 `harness_run.json`（不自动触发业务断言失败，且定量评分不决定 CLI 退出码）。
  2. **显式导入 CLI**：使用 `benchmark_gold.py ui-checks PROJECT DOCUMENT [--merge|--replace] [--metric M] [--reference APP_B]` 将预先从 `reference_b` 采集的 AX JSON 与窗口 PNG 导入 `ui_checks.json` 与 `evidence/ui/<check_id>/`。CLI 默认按 `check_id` 合并（等价 `--merge`，保留既有自动采证）；传 `--replace`（或 JSON `"merge": false`）仅替换非冻结检查点（配合 `--metric UI` 限定该指标），已冻结指标的检查点始终按既有归属自动保留不可覆盖或移除；一旦任一指标冻结，全局 `normalization` 与 `u2` 配置亦锁定不可修改。`generate` 删除或重命名用例时同步清理对应失效 UI 检查点。
- **三项 UI 指标契约摘要**（完整实现见内嵌的 `benchmark_harness/ui_scoring.py`）：
  - **`s1`（`schema_version: 2`，`mode: "semantic_v2"`）**：由 `benchmark_harness.ui_scoring.extract_s1_assertions` 提取，跳过菜单栏、窗口 chrome、布局容器、`AXColumn` 与**所有被动 `AXStaticText`（包括 WKWebView DOM 文本节点即使附带 `AXShowMenu`/`AXPress`/`AXScrollToVisible` 动作也绝不误判为交互控件）**，**绝不生成 `identifier`**；提取无名 `window`/`dialog` 宏观面、按宏观作用域归组的命名交互控件（`min_count` + `enabled`）、无名主交互组件与各 `list` 的语义 `item_count`，并使用 `manifest["brand_tokens"]`、内置随机存储键/UUID 规则及 `manifest["normalization"]["dynamic_text"]` 对品牌名与动态文本做脱敏归一。v2 校验严格**禁止在 `selector`（含嵌套 `ancestor`）及 `attributes` 中包含 `identifier`**，强制校验 `role_group` 属于 14 组 `ROLE_GROUPS`；且 `s1.status == "applicable"` 时 `assertions` 必须非空（自动提取为空时自动标为 `status: "not_applicable"`，手动导入空 `assertions` 标 `applicable` 直接拒收）。
  - **`u1`（Decision 4：独立 `UI` 套件取消 `business_predicates` 兜底）**：`capture_ui_checkpoint` 默认 `window_ms=None`，仅在提供时延/转换参数时启用（启用后默认采样窗口 `2000` ms），记录参考观察耗时、`before_ax` 摘要、布尔 `state_changed` 与可选 `state_change_reason`；**静态门禁禁止在测试代码中硬编码 `state_changed=True`**。对于归属 `metric == "UI"` 的检查点，评测引擎**严禁**将用例 `passed`/`failed` 反推为 `business_predicates`，亦不接受无证据的单独 `state_changed=True`——必须由真实 `before_ax`/`ax_snapshot` 语义差异、公开状态源差异（`before_sources`/`final_sources` 或多样本差异）或显式非空 `state_change_reason` 证实状态转换（否则判为 `pre_action_unavailable_unverified_transition`）；旧版 `F1`–`D4` 归属检查点保留 `business_predicates` 兼容回退以支持历史 Gold。
  - **`u2`**：采用 `v1.0-three-metrics`（SSIM 0.35 / LPIPS 0.35 / PSNR 0.30）；`[blackbox]` 内置 `numpy`/`pillow` 保证跨机确定性 SSIM/PSNR，无 PyTorch/`[visual]` 时降级为 SSIM 主导权重（SSIM 0.85 / PSNR 0.15）并显式标注 `lpips_missing`，避免细微字体/间距像素偏移触发 PSNR 误杀。

## 测试实现与统一工具集（`testkit`）

统一黑盒测试工具位于 `scripts/benchmark_harness/testkit/` 与 `scripts/benchmark_harness/metric_plugin.py`：

- `testkit/ax_helpers.py`、`testkit/verifier_helpers.py`（及 `benchmark_harness.testkit` 顶层导出）：提供窗口/控件查找、语义等待、动作执行、断言辅助以及基于 `native/ax.swift dump` 的 `dump_ax_snapshot(pid)`（返回 S1/U1 要求的原生 `{"roots": [...]}` 快照），支持自动识别 Electron 与 WKWebView（`WebKit.framework`）应用并启用 `AXManualAccessibility`。注意 `ax.wait_for(role=..., name=..., name_contains=..., value=..., enabled=...)` / `ax.find(role=...)` 的 `role` 参数使用映射后的小写角色名（如 `"button"`、`"label"`、`"text_field"`，而非 `"AXButton"`），返回 `AXElement` 对象列表（通过 `.id` / `.name` / `.value` 等属性访问，而非 `dict`；`.text` 仅由 `find_text_elements()` 填充）。编写异步 UI 或多条件状态断言时，须优先使用 `ax.wait_for(...)` 或 `testkit` 的标准轮询断言助手 **`wait_until(predicate, *, timeout=8.0, interval=0.25, max_attempts=None, desc="condition", ignore_exceptions=())`**（及其别名 `eventually`，返回首个为真的 `predicate()` 结果，超时抛出含 `desc`/尝试次数/耗时的 `AssertionError`）；**强化后的 AST 静态门禁会拒收任何轮询包装外的单次 `ax.find`/`ax.find_text_elements`/`ax.get` 及同文件单层 AX 查询 helper 断言（包括先 `eventually`/`wait_for` 后两行式单次 `ax.find`）**。
- `testkit/plugin.py`：提供隔离实例与按需 fixture（`launch_app`、`ax`、`ax_for`、`dump_ax_snapshot`、`fresh_work_dir`、`capture_ui_checkpoint`、`record_ui_result` 等）：
  - 当用例同时声明 `(launch_app, ax)` 时，`ax` 作为惰性代理自动绑定到本用例最近一次 `launch_app(...)` 启动的进程 PID（不再多启第二个默认实例）；也可使用 `ax_for(pid)` 显式绑定指定进程或 PID。
  - 传给 `capture_ui_checkpoint` 的 `ax_snapshot` / `before_ax` **必须**使用 `dump_ax_snapshot(pid)` fixture（或 `ax.dump_snapshot()`）采集原生 `{"roots": [...]}` 结构，**切勿传入 `ax.tree()`**（`ax.tree()` 仅用于调试查看，与 S1/U1 格式不兼容）。
- `testkit/gold_bridge.py`：提供 `GoldContext`（封装 `MetricGold`），暴露 `u2_config`、`get_ui_check(check_id)`（支持精确 `check_id` 或无歧义 `case_id`）、`score_s1`、`score_u1`、`score_u2`、`reference_screenshots_dir`、`list_targets`。
- `metric_plugin.py`：向测试注入只读 `gold_case`，并负责将 `ui_captures` 与 `ui_results` 持久化写入单用例 `result.json`。

```python
import time
from benchmark_harness.testkit import wait_until

# 1. 业务指标示例（suites/F1/：禁止调用 capture_ui_checkpoint）
def test_create_collection(launch_app, ax, fresh_work_dir, gold_case):
    # 在隔离工作目录启动被测应用（ax 自动惰性绑定该 launch_app PID；亦可用 ax_for(pid) 显式绑定）
    launch_app(work_dir=fresh_work_dir)
    # 通过公开菜单/快捷键/语义控件完成 gold_case 描述的操作
    # 注：ax.wait_for(role="button", ...) 接收映射后的小写角色名（非 "AXButton"），返回 AXElement 对象（访问 .id/.name/.value，非 dict；.text 仅由 find_text_elements() 填充）
    # 断言真实业务结果：优先使用 ax.wait_for(...) 或 wait_until(lambda: ..., timeout=8.0, interval=0.25, desc=...)，严禁轮询外的单次 ax.find/ax.get 断言
    wait_until(lambda: ax.find(role="row", name_contains="Research"), timeout=8.0, interval=0.25, desc="新建分类可见")
    raise NotImplementedError("实现并在 reference_b 上实际验证通过后再提交")

# 2. 独立 UI 套件示例（suites/UI/：确定性播种 -> launch_app -> 单步交互 -> capture_ui_checkpoint）
def test_ui_create_collection_view(launch_app, ax, dump_ax_snapshot, fresh_work_dir, capture_ui_checkpoint):
    # 可先通过 data-interfaces.json 公开接口或 suites/UI/fixtures/ 向 fresh_work_dir 播种确定性视图状态
    pid = launch_app(work_dir=fresh_work_dir)
    before_ax = dump_ax_snapshot(pid)  # 或 ax.dump_snapshot()，产出原生 {"roots": [...]} 快照（切勿传 ax.tree()）
    t0 = time.monotonic()
    # 执行 1 步目标交互并等待反馈稳定
    wait_until(lambda: ax.find(role="row", name_contains="Research"), timeout=8.0, interval=0.25, desc="视图刷新完成")
    response_ms = round((time.monotonic() - t0) * 1000.0, 2)
    after_ax = dump_ax_snapshot(pid)
    # 若为纯视觉/画布等非 AX 变化，须显式传 state_change_reason="..."；严禁硬编码 state_changed=True
    capture_ui_checkpoint(
        "UI_CREATE_COLLECTION_CP",
        ax_snapshot=after_ax,
        before_ax=before_ax,
        screenshots=[],
        response_ms=response_ms,
        label="新建分类后的主窗口状态",
    )
    raise NotImplementedError("实现并在 reference_b 上实际验证通过后再提交")
```

- **禁止耦合私有实现**：测试不得导入 B 的私有代码、硬编码私有 AXIdentifier 或开发机内部路径。公开可编程数据接口须在根目录 README 和 data-interfaces.json 中明确交付，套件所需样例与帮助代码通过 files 一并封装。若候选 `C` 交互布局不同，可在 `harness.py test` 或 `harness.py blackbox run` 中通过 `--tests DIR` 指定对应候选的测试实现目录（`<DIR>/<METRIC>/tests/...`，节点名与用例一致），运行记录自动保存实际测试文件摘要。
