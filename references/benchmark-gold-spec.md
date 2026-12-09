# Gold 用例格式与指标细则

本页直接复用原 replicate-macos-app 的同名 reference；仅调整 B 接入、文件绑定和命令范围。

本页定义 v2 `metric-cases` Benchmark Gold 的唯一目录结构、JSON 契约、去重与失效规则、UI 检查格式与测试工具集；生产流程见 [Benchmark Gold](benchmark-gold.md)，评测命令见 [评测与报告](benchmark-gold.md)。完整命令参数与输入 JSON 摘要见 `benchmark_gold.py <子命令> --help`。

## 包结构与 `manifest.json`（Schema v2）

```text
<project>/benchmark_gold/
├── manifest.json                         # schema_version=2, format="metric-cases"
├── metrics/{F1,F2,D1,D3,D4}.json         # 五套独立分指标用例目录
├── suites/{F1,F2,D1,D3,D4}/...           # 各指标命名空间下的 pytest 文件与自有 fixture 资源
├── ui_checks.json                        # 可选 v2 界面基准检查（schema_version=2, format="metric-ui-checks"）
├── validation/{F1,F2,D1,D3,D4}.json      # 最近一次通过的 reference_b 验证回执
└── evidence/
    ├── {F1,F2,D1,D3,D4}/<case_id>/       # 仅保留最近一次通过的验证日志（失败尝试不落盘）
    │   └── pytest.log, command.json, result.json, toolkit-results.json
    └── ui/<check_id>/                    # ui_checks.json 引用的 reference_b AX JSON 与窗口 PNG
```

- **包外归档与零膨胀**：
  - 修订某指标时，历史版本归档到 `benchmark_gold/` 之外的 `<project>/replica/gold-history/<metric>/<uuid>/`（`reset-reference` 归档到 `replica/gold-history/reference-reset/<uuid>/`），且 `manifest.json["files"]` 自动排除 `manifest.json`、`.DS_Store`、`.gold.lock`、`__pycache__`、`.pytest_cache` 与任何 `history/` 路径。
  - `validate` 在 `<project>/replica/work/gold-validation/metric-run-<uuid>/` 中执行：失败时不向 `benchmark_gold/evidence/<metric>/` 写入日志（并清理过期的 `validation/<metric>.json` 与 `evidence/<metric>/`）；通过时先清空旧 `evidence/<metric>/`，仅复制本轮通过日志到确定路径。
  - `generate` 会删除该指标旧的 `validation/<metric>.json` 与 `evidence/<metric>/`；`export` 仅打包 `manifest.json` 与 `manifest["files"]` 所列文件。
- **`manifest.json` 核心字段**：
  - `schema_version: 2`、`format: "metric-cases"`、`gold_id`、`version`（`manifest["version"]` 与 `metrics[m]["version"]` 统一默认 `"v1"`）。
  - `status`：全部 5 个指标冻结时为 `"frozen"`；全部 5 个指标处于 `validated`/`frozen` 时为 `"validated"`；否则为 `"draft"`。
  - `created_at`、`updated_at`、`manifest_sha256`（不含 `manifest_sha256` 字段本身的摘要）。
  - `minimums` 与 `minimums_reason`：默认 `{"F1": 100, "F2": 40, "D1": 40, "D3": 40, "D4": 40}`。必须精确包含这 5 个键且每个值均为 `>= 1` 的整数；若任一项偏离默认值，**必须提供非空 `minimums_reason`**。任一指标已处于 `frozen` 时禁止修改全局 `minimums`、`normalization` 与 `u2` 配置。
  - `reference_b`：权威 Ground Truth 参考版 `B` 的身份信息（`app_identity(B)`，含 `path`、`name`、`bundle_id`、`app_sha256`）。
  - `original_a`：保留为 `null` 的兼容字段，本 Skill 不使用原版软件。
  - `project_binding`：本 Skill 通过 `.ax-skill` 绑定 B 的构建、源码、契约与验证证据。
  - `role_equivalence`（14 组语义 `ROLE_GROUPS`）、`normalization`（`{"dynamic_text": [], "ignore_identifiers": []}`）、`brand_tokens`（按最长优先排列的 `B` 品牌词列表，供 S1 提取脱敏）。
  - `metrics`：`{M: {"version", "status", "definition_sha256", "suite_files", "case_count"}}`。
  - `ui_checks`：`{"path": "ui_checks.json", "sha256", "count", "s1_count", "u1_count", "u2_count", "u2_formula_version": "v1.0-three-metrics", "status": "not_configured" | "configured"}`。
  - `files`：包内全部受控文件的相对路径与 SHA-256 映射。

## 单指标输入 JSON（`generate`）

下例为单条草案示例（未达 `F1` 默认 100 项的冻结门槛，可保存为 `draft` 调试，但不能冻结）。如需调整门槛，可在顶层同时提供 `minimums` 与非空 `minimums_reason`：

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

三类数据指标默认各至少 40 条独立用例（可配自定义 `minimums` + `minimums_reason`），各自具备独立前置准备、独立 pytest 节点与独立结果文件，严禁混标 F 类或互相多标，也严禁依赖 F1/F2 的执行成功或遗留文件：

- **`D1`（持久化与恢复）**：核对增删改、正常保存重开及适用异常恢复后的真实业务实体、字段、数量与关联关系（界面弹出“成功”提示不算落盘证据）。
- **`D3`（数据完整性与关系）**：校验唯一性约束、引用完整性、删除级联、取消或失败时的原子性，以及无关记录未被误改。
- **`D4`（外部数据传输正确性）**：比较导入、导出、剪贴板、拖放等外部数据传输前后的内容正确性（URL Handler 等非数据传输型外部系统交互归入 `F1`）；数据准备、文件解析与比较方式、通过条件及工具不可用时的上报要求，见 [D4 的指标说明](d4-metric.md)。
- **跨实现数据读取与接口契约**：
  - 生成 `D1`/`D3` 的 Gold 与测试程序时，必须通过软件公开提供的可编程数据访问接口读取已有记录、字段值和对象关系；在 `B` 上实际读取并核实 Gold 预期，测试时调用当前被测 App 的接口对真实数据执行断言。实体、字段和关系见 [公开数据接口](data.md)，调用方式写入 B 根目录 README 和 data-interfaces.json。
  - **`D4` 读取口径**：直接解析真实外部文件、剪贴板或拖放两端内容进行比较；接收端没有独立文件时，按 [D4 的指标说明](d4-metric.md) 通过应用的可编程数据访问接口读取实际接收内容。
- **持久化存储读取边界**：用于数据验证的可编程数据访问接口必须实际查询持久化存储（数据库或磁盘工作文件/文档包等）中的已提交记录、字段值和对象关系，不得仅返回进程内对象、界面状态或 ORM／应用层业务缓存。使用前须确认接口的实际读取路径；对于存在应用层缓存的接口，须使用能够从持久化存储重新加载数据的调用方式，以已提交的落盘数据作为断言依据。数据库引擎或操作系统自身的正常底层缓存不属于此处排除的应用层缓存。

## UI 检查契约（`ui_checks.json`：S1 / U1 / U2）

`benchmark_gold/ui_checks.json` 存放从 **`reference_b`** 采集的界面评分基准（`schema_version: 2`，`format: "metric-ui-checks"`），引用的 AX JSON 与无损窗口 PNG 存放在 `benchmark_gold/evidence/ui/<check_id>/`：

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
      "id": "UI_CREATE_COLLECTION",
      "case_id": "F1_CREATE_COLLECTION",
      "metric": "F1",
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
          "ax": "evidence/ui/UI_CREATE_COLLECTION/reference_b.ax.json",
          "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
        }
      },
      "u1": {
        "status": "applicable",
        "window_ms": 2000,
        "observed_response_ms": 180,
        "capture_method": "before_after_ax",
        "before_ax": {
          "path": "evidence/ui/UI_CREATE_COLLECTION/before.ax.json",
          "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
        },
        "state_changed": true
      },
      "u2": {
        "status": "applicable",
        "reference_images": [
          {
            "path": "evidence/ui/UI_CREATE_COLLECTION/window_0.png",
            "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
          }
        ]
      }
    }
  ]
}
```

- **两条采集路径（产物完全一致）**：
  1. **运行时 fixture 自动采证（推荐）**：在 pytest 用例中调用 `capture_ui_checkpoint(check_id, *, ax_snapshot=..., before_ax=..., screenshots=..., response_ms=..., window_ms=None, capture_status="ok", label="", state_changed=None, business_predicates=None)`。**`window_ms` 默认为 `None`**——仅当提供响应时延或状态转换字段（`response_ms`、`before_ax` 或 `state_changed`）时才启用 U1（提供时延/转换字段但省略 `window_ms` 时默认按 `2000` ms 窗口计算；缺少这些字段的静态 S1/U2 检查点保持 `u1.status = "not_applicable"`，避免静态回放误败）。在 `benchmark_gold.py validate` 阶段（`GOLD_CAPTURE_UI_REF=1`，对象为 `reference_b`），系统拒绝 `capture_status != "ok"` 的残缺采集，自动提取 `S1` `semantic_v2` 断言、复制参考 AX/PNG 到 `evidence/ui/<check_id>/`、合并写入 `ui_checks.json` 并原子封存 `manifest.json`；在 `harness.py replay PROJECT` 中回放同一 B，记录实际状态变化和耗时，通过原 GoldContext 计算 S1/U1/U2 并写入 result.json（不自动触发业务断言失败）。
  2. **显式导入 CLI**：使用 `benchmark_gold.py ui-checks PROJECT DOCUMENT [--replace] [--metric M]` 将预先从 `reference_b` 采集的 AX JSON 与窗口 PNG 导入 `ui_checks.json` 与 `evidence/ui/<check_id>/`。CLI 默认按 `check_id` 合并（保留既有自动采证）；传 `--replace`（或 JSON `"merge": false`）仅替换非冻结检查点（配合 `--metric` 限定该指标），已冻结指标的检查点始终按既有归属自动保留不可覆盖或移除；一旦任一指标冻结，全局 `normalization` 与 `u2` 配置亦锁定不可修改。`generate` 删除或重命名用例时同步清理对应失效 UI 检查点。
- **三项 UI 指标契约摘要**（完整公式与降级规则见 [界面自动评分指标](metrics-and-test-programs.md)）：
  - **`s1`（`schema_version: 2`，`mode: "semantic_v2"`）**：由 `benchmark_harness.ui_scoring.extract_s1_assertions` 提取，跳过菜单栏、窗口 chrome、布局容器、`AXColumn` 与被动 `AXStaticText`，**绝不生成 `identifier`**；提取无名 `window`/`dialog` 宏观面、按宏观作用域归组的命名交互控件（`min_count` + `enabled`）、无名主交互组件与各 `list` 的语义 `item_count`，并使用 `manifest["brand_tokens"]` 对 `B` 品牌名做脱敏归一。v2 校验严格**禁止在 `selector`（含嵌套 `ancestor`）及 `attributes` 中包含 `identifier`**，强制校验 `role_group` 属于 14 组 `ROLE_GROUPS`；且 `s1.status == "applicable"` 时 `assertions` 必须非空（自动提取为空时自动标为 `status: "not_applicable"`，手动导入空 `assertions` 标 `applicable` 直接拒收）。
  - **`u1`**：`capture_ui_checkpoint` 默认 `window_ms=None`，仅在提供时延/转换参数时启用（启用后默认采样窗口 `2000` ms），记录参考观察耗时、`before_ax` 摘要与布尔 `state_changed`；B 回放时优先消费测试实际采集的布尔 `state_changed`，未传时再比对动作前后 AX 语义摘要。
  - **`u2`**：采用 `v1.0-three-metrics`（SSIM 0.35 / LPIPS 0.35 / PSNR 0.30）；`[blackbox]` 内置 `numpy`/`pillow` 保证跨机确定性 SSIM/PSNR，无 PyTorch/`[visual]` 时自动重归一标注 `lpips_missing`。

## 测试实现与统一工具集（`testkit`）

统一黑盒测试工具位于 `scripts/benchmark_harness/testkit/` 与 `scripts/benchmark_harness/metric_plugin.py`：

- `testkit/ax_helpers.py`、`testkit/verifier_helpers.py`：提供窗口/控件查找、语义等待、动作执行、断言辅助以及基于 `native/ax.swift dump` 的 `dump_ax_snapshot(pid)`（返回 S1/U1 要求的原生 `{"roots": [...]}` 快照）。注意 `ax.wait_for(role=...)` / `ax.find(role=...)` 的 `role` 参数使用映射后的小写角色名（如 `"button"`、`"label"`、`"text_field"`，而非 `"AXButton"`），返回 `AXElement` 对象列表（通过 `.id` / `.name` / `.value` 等属性访问，而非 `dict`；`.text` 仅由 `find_text_elements()` 填充）。
- `testkit/plugin.py`：提供隔离实例与按需 fixture（`launch_app`、`ax`、`ax_for`、`dump_ax_snapshot`、`fresh_work_dir`、`capture_ui_checkpoint`、`record_ui_result` 等）：
  - 当用例同时声明 `(launch_app, ax)` 时，`ax` 作为惰性代理自动绑定到本用例最近一次 `launch_app(...)` 启动的进程 PID（不再多启第二个默认实例）；也可使用 `ax_for(pid)` 显式绑定指定进程或 PID。
  - 传给 `capture_ui_checkpoint` 的 `ax_snapshot` / `before_ax` **必须**使用 `dump_ax_snapshot(pid)` fixture（或 `ax.dump_snapshot()`）采集原生 `{"roots": [...]}` 结构，**切勿传入 `ax.tree()`**（`ax.tree()` 仅用于调试查看，与 S1/U1 格式不兼容）。
- `testkit/gold_bridge.py`：提供 `GoldContext`（封装 `MetricGold`），暴露 `u2_config`、`get_ui_check(check_id)`（支持精确 `check_id` 或无歧义 `case_id`）、`score_s1`、`score_u1`、`score_u2`、`reference_screenshots_dir`、`list_targets`。
- `metric_plugin.py`：向测试注入只读 `gold_case`，并负责将 `ui_captures` 与 `ui_results` 持久化写入单用例 `result.json`。

```python
def test_create_collection(launch_app, ax, dump_ax_snapshot, fresh_work_dir, gold_case, capture_ui_checkpoint):
    # 1. 在隔离工作目录启动被测应用（ax 自动惰性绑定该 launch_app PID；亦可用 ax_for(pid) 显式绑定）
    pid = launch_app(work_dir=fresh_work_dir)
    before_ax = dump_ax_snapshot(pid)  # 或 ax.dump_snapshot()，产出原生 {"roots": [...]} 快照（切勿传 ax.tree()）
    # 2. 通过公开菜单/快捷键/语义控件完成 gold_case 描述的操作
    #    注：ax.wait_for(role="button", ...) 接收映射后的小写角色名（非 "AXButton"），返回 AXElement 对象（访问 .id/.name/.value，非 dict；.text 仅由 find_text_elements() 填充）
    # 3. 断言真实业务结果（普通 pytest 断言即为最终业务判断）
    # 4. 按需调用 capture_ui_checkpoint("UI_CREATE_COLLECTION", ax_snapshot=ax.dump_snapshot(), before_ax=before_ax, screenshots=..., response_ms=...)
    raise NotImplementedError("实现并在 reference_b 上实际验证通过后再提交")
```

- **禁止耦合私有实现**：测试不得导入 B 的私有代码、硬编码私有 AXIdentifier 或开发机内部路径。公开可编程数据接口须在根目录 README 和 data-interfaces.json 中明确交付，套件所需样例与帮助代码通过 files 一并封装。
