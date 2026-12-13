# Benchmark Gold 生产与 B 回放

本页直接复用原 replicate-macos-app 的最新生产流程；仅适配已修缮 B 的配置、锁版与执行边界。测试程序随统一入口交付，后续按需评测候选软件 C。

**基本原则**：生成F类测试程序时，覆盖软件常用、主要的功能点和具有代表性的完整工作流，同时尽量挑选难度较高，难以复刻，容易失败的点进行生成。

## 前提与边界

- 先按 [修缮验收](verification.md) 完成 AX、公开数据接口、产品规格保持与回归验证，执行 `readiness.py lock` 锁定 B。软件修缮范围独立于测试选例和数量。
- Gold 生产与 B 回放命令核对 `.ax-skill` 锁版、当前源码、应用与契约。`--reference` 仅用于核对同一 B，不允许切换其他应用。不接入原 Skill 的 A→B 开发阶段或人工验收编排。
- 在项目根目录维护 [公开数据接口契约](benchmark-gold-spec.md#公开数据接口契约data-interfacesjson) 与 `README.md` 调用说明。生成 Gold 时同步封装 `data-interfaces.json`，冻结与导出时再次核对。
- 用例与工具契约见 [Gold 用例格式与指标细则](benchmark-gold-spec.md)。`freeze`、`export` 是可选封装；B 上真实通过和交付是完成条件。

## 五套业务/数据指标 + 独立 `UI` 套件与三项界面指标

分别独立生产 `F1`、`F2`、`D1`、`D3`、`D4` 五套业务/数据用例目录（`metrics/<指标>.json` 与 `suites/<指标>/`），并在独立 `UI` 套件通道（`--metric UI`：`metrics/UI.json`、`suites/UI/`、`validation/UI.json`、`evidence/UI_suite/<case_id>/`）中采集 `S1`/`U1`/`U2` 界面基准（`ui_checks.json` 与 `evidence/ui/<check_id>/`）：

| 指标 | 默认最低数量 | 核心评测目标 |
| --- | ---: | --- |
| **`F1`** | 250 | 单项用户可见功能及具体业务结果 |
| **`F2`** | 80 | 由至少 2 个不同 `F1` 构成、在同一实例内连续执行的完整工作流 |
| **`D1`** | 150 | 保存、重开与适用异常恢复后的真实持久化业务数据 |
| **`D3`** | 150 | 唯一性、引用完整性、级联、取消/失败原子性与无关数据不变性 |
| **[`D4`](d4-metric.md)** | 40 | 外部数据传输前后的内容正确性（数据准备及解析比较要求见专门说明；URL Handler 等非数据传输交互归 `F1`） |
| **`UI`**（独立 UI 套件） | 10 | 独立承载 `S1`/`U1`/`U2` 界面结构、交互响应与视觉基线采集（安全下限 `3`；GUI 应用整包冻结/导出必选，纯 CLI/无头应用免选） |

- **`D1`/`D3`/`D4` 数据访问边界与反“水测试”红线**：`D1`/`D3`（及无独立输出文件的 `D4` 接收端）须通过软件公开提供的可编程数据访问接口读取持久化存储中已提交的真实数据（排除进程内状态与应用层缓存）；同时须严守 [D1/D3 反“水测试”红线](benchmark-gold-spec.md#d1d3-反水测试红线)（`D1` 严禁 GUI 应用纯无头 CLI 假装重启、必测 NFC 重音文本与真实二进制附件及真实 GUI 设置键；`D3` 严禁仅测 CLI 参数报错，须覆盖 GUI 取消/失败回滚原子性、级联删除与无关记录不变性）。接口契约与数据读取边界见 [D1、D3、D4 独立口径](benchmark-gold-spec.md#d1d3d4-独立口径) 与 [D4 的指标说明](d4-metric.md)。
- **可配置 `minimums`、安全下限与业务/`UI` 独立冻结锁**：业务指标默认门槛为 `250/80/150/150/40`（安全下限 `10/5/10/10/5`），独立 `UI` 套件默认门槛 `minimums["UI"] = 10`（安全下限 `3`）。若软件实际能力边界确实需要调整，可在输入 JSON 中提供正整数 `minimums` 及**具体有意义的 `minimums_reason`**（降低 `UI < 10` 也可提供 `minimums_per_metric_reasons["UI"]`，拒绝空泛占位词）；原工具在 `project_binding.scope` 提供已确认能力/工作流清单时还会按范围检查数量：若已确认范围包含 `>= 5` 个工作流，**禁止将 `F2` 压缩至 `< 5`**，若包含 `>= 10` 个功能，**禁止将 `F1` 压缩至 `< 10`**，且在包含 `>= 5` 个功能时将任一指标压缩至安全下限以下（含 `UI < 3`）、或将 `D1`/`D3` 压缩至默认值 50%（`< 75`）以下时，均必须提供逐指标 `minimums_per_metric_reasons`。**业务指标（`F1`–`D4`）与 `UI` 套件的 `minimums` 冻结锁彼此独立**：任一业务指标冻结后锁定 `F1`–`D4` 的 `minimums`，但仍可独立新增、调整、验证并冻结 `UI` 套件（反之，`UI` 冻结后锁定 `minimums["UI"]`，仍可独立调整未冻结的业务指标）；一旦任一指标处于 `frozen`，全局 `gui_coverage_reason`、`ui_coverage_reason`、`normalization` 与 `u2` 配置均锁定不可再修改。
- **独立 `UI` 套件硬解耦（Decision 1A / 2A）与静态卫生门禁**：1 条用例只属于 1 个指标，对应 1 个未参数化的 pytest 节点，在独立子进程中执行；跨指标全局 `semantic_key` 去重拒绝改名、换标签或复制断言凑数，编写者同时须人工复核语义近似用例。`generate` 与 `MetricGold` 加载期间同步执行以下硬门禁：
  - **业务套件与 `UI` 套件严格解耦（Decision 1A）**：新建 Gold 在 `generate` 阶段**硬阻断**在业务指标（`F1`/`F2`/`D1`/`D3`/`D4`）用例中调用 `capture_ui_checkpoint(...)`；`validate` 仅在 `--metric UI` 时设置 `GOLD_CAPTURE_UI_REF=1` 并自动采证写入 `ui_checks.json`（永不从 `F1`–`D4` 验证中收获 UI 基线）。每条 `UI` 用例必须调用 `capture_ui_checkpoint(...)`（直接或经同文件/套件辅助函数），且当 `F1` 包含真实 GUI 启动时，全部 `UI` 用例都须启动并交互真实 GUI 实例。已构建的历史 v2 Gold（含 `F1`/`F2` 归属的 `ui_checks.json`）在加载、评测与核验层面保持 100% 向后兼容。
  - **GUI 应用整包冻结/导出 `UI` 门禁（Decision 2A）**：当 Gold 为 GUI 应用（`F1`/`F2` 包含 GUI 执行覆盖）时，整包 `freeze`（省略 `--metric`）与 `export` **强制要求包含已冻结的独立 `UI` 套件**（且 `ui_checks.json` 至少含 1 个归属 `UI` 的检查点），除非在生成配置中显式提供具体非空泛的 `ui_coverage_reason`（或 `gui_coverage_reason`）说明豁免原因；纯 CLI/无头应用不强制要求 `UI` 套件。
  - **静态测试卫生与 GUI 覆盖门禁**：**拒绝向 `capture_ui_checkpoint(...)` 硬编码 `state_changed=True`**、**拒绝轮询包装外的单次 `ax.find`/`ax.find_text_elements`/`ax.get` 及同文件单层 AX 查询 helper 断言（即便前置有 `eventually`/`wait_for` 亦不可豁免，请改用 `ax.wait_for(...)` 或 `testkit` 的 `wait_until(...)`）**、**要求 `F2` 在真实 GUI 实例中运行（拒绝纯 CLI/无头 `F2`）**、**禁止 `F1` 超过半数用例仅为 CLI/无头调用而缺少具体 `gui_coverage_reason`**、**禁止 GUI 应用的 `D1` 为 100% 纯无头 CLI 或低于 25% 真实 GUI 写入重开门槛（总用例 `>= 4` 时至少 `ceil(total/4)` 条 GUI，除非提供具体 `gui_coverage_reason`）**，并在 `status`/`check`/`validate` 中显式输出各指标 GUI/CLI 占比、`ui_suite` 状态与 `D3` 告警（`execution_coverage`）。
- **三项界面指标（`S1`/`U1`/`U2`）**：由独立 `UI` 套件以 `reference_b` 的 AX 树、动作前后响应与无损窗口 PNG 为基准写入 `ui_checks.json`（`metric: "UI"`，`case_id: "UI_..."`），供 B 回放及后续评测 `C` 自动计算 `S1`（`semantic_v2`，排除被动 `AXStaticText` 含 WKWebView 文本节点并自动脱敏随机存储键/UUID）、`U1`（交互反馈；对 `metric == "UI"` 检查点禁止从用例通过反推 `business_predicates`，强制校验真实 `before_ax`/`ax_snapshot` 差异、公开状态差异或显式 `state_change_reason`）与 `U2`（`v1.0-three-metrics`：SSIM/LPIPS/PSNR，无 LPIPS 降级时以 SSIM 为主导）。`UI` 用例编写规范见 [独立 `UI` 套件与 UI 检查契约](benchmark-gold-spec.md#ui-检查契约ui_checksjsons1--u1--u2)。

## 执行流程

在每次 Shell 中先定义 `SKILL_DIR`、`PROJECT_DIR` 和 `APP_B`。命令直接使用本 Skill 的独立入口：

```bash
python3 "$SKILL_DIR/scripts/benchmark_gold.py" plan "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-f1.json" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-f2.json" --metric F2
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-d1.json" --metric D1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-d3.json" --metric D3
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-d4.json" --metric D4
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-ui.json" --metric UI
python3 "$SKILL_DIR/scripts/benchmark_gold.py" validate "$PROJECT_DIR" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" validate "$PROJECT_DIR" --metric UI
python3 "$SKILL_DIR/scripts/benchmark_gold.py" ui-checks "$PROJECT_DIR" "$PROJECT_DIR/replica/work/ui-checks.json" --metric UI --merge
# 各指标在 B 上验证通过后，可选执行 freeze 与 export：
python3 "$SKILL_DIR/scripts/benchmark_gold.py" freeze "$PROJECT_DIR" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" freeze "$PROJECT_DIR" --metric UI
python3 "$SKILL_DIR/scripts/benchmark_gold.py" check "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" status "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" export "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-v1.zip"
# 若重编 reference_b（尤其 ≥2 项指标已 validated/frozen）需统一重绑：
python3 "$SKILL_DIR/scripts/benchmark_gold.py" reset-reference "$PROJECT_DIR" --reason "重编 reference_b 后统一重绑"
```

1. **`plan`**：汇总当前 `manifest.json` 状态、`ui_suite` 状态、`minimums` 缺口与安全下限（`minimum_safety_floors`，含 `UI` 默认 `10`/安全下限 `3`）、`execution_coverage`、`data-interfaces.json` 状态，以及项目中可参考的材料（`.ax-skill/project.json`、`testability/inventory.json`、`testability/verification.json`、`contracts/ax-contract.json`、`data-interfaces.json`、`public-contract.md`），支持 `--metric M`（`F1`/`F2`/`D1`/`D3`/`D4`/`UI`）只看单项及 `--reference "$APP_B"` 显式绑定参考版。这些材料供设计用例参考，不要求硬编码旧探索 ID。
2. **`generate`**：校验目标指标（`F1`/`F2`/`D1`/`D3`/`D4`/`UI`）输入 JSON 的结构、全局 ID 唯一性、跨指标 `semantic_key` 去重、`test` 未参数化 pytest AST 节点、**Decision 1A 隔离门禁（禁止在 `F1`–`D4` 中调用 `capture_ui_checkpoint(...)`，且要求 `UI` 套件每条用例均调用 `capture_ui_checkpoint(...)`）**、静态卫生门禁（禁用 `state_changed=True` 硬编码与轮询外单次 `ax.find`/`ax.find_text_elements`/`ax.get`/helper 断言）、`F1`/`F2`/`D1`/`UI` GUI 覆盖门禁（并输出 `D3` 占比提示）、`minimums` 安全下限（`10/5/10/10/5`、`UI: 3` 与 `D1`/`D3 < 75` 逐指标理由）与项目根目录 `data-interfaces.json` 合法性（可传同一 B 的 `--reference "$APP_B"` 核对 `reference_b` 与 `brand_tokens`）；将旧版指标归档到包外 `replica/gold-history/<metric>/<uuid>/`，清理旧 `validation/<metric>.json`、`evidence/<subdir>/`（`UI` 使用 APFS 大小写安全的 `evidence/UI_suite/`）及该指标中已删除/重命名 `case_id` 对应的失效 UI 检查点，写入 `metrics/<metric>.json`、`suites/<metric>/` 并同步锚定 `data-interfaces.json`（若存在）后封存 `manifest.json`（默认 `version: "v1"`）。数量未达 `minimums` 时保留为 `draft` 供继续补全，不可冻结；若更新 `F1` 改动了 `F2` 引用的用例，自动将 `F2` 降级为 `draft` 并清除 `validation/F2.json` 与 `evidence/F2/`。
3. **`validate`（在 `reference_b` 上真机验证与 `--metric UI` 采证）**：
   - 按 [桌面操作与测试实例](environment.md#桌面操作与测试实例) 准备桌面并提醒用户暂勿操作键鼠。
   - 在隔离临时目录 `<project>/replica/work/gold-validation/metric-run-<uuid>/` 中逐例启动独立 pytest 子进程验证目标指标（从 `.ax-skill/project.json` 读取锁定 B；可传同一 B 的 `--reference "$APP_B"` 与 `--cache "$CACHE_DIR"`）。
   - **跨指标 `reference_b` 一致性**：一旦已有任一指标处于 `validated`/`frozen` 或存在 `project_binding`，所有指标（含 `UI`）必须针对完全相同的 `reference_b`（`app_sha256` 与 `bundle_id` 一致）验证。若重建了新版 `reference_b`，使用下方 `reset-reference` 统一重绑。
   - **`F2` 依赖摘要绑定**：验证 `F2` 时校验全部引用 `F1` 存在，并在 `validation/F2.json` 写入强制校验的 `f1_dependencies_sha256`（及溯源用的 `f1_definition_sha256`）。
   - **仅 `--metric UI` 自动采证与 APFS 安全目录隔离（Decision 1A）**：`validate` **仅在 `--metric UI` 时启用 `GOLD_CAPTURE_UI_REF=1`**，拒绝 `capture_status != "ok"` 的残缺采集，自动提取 `S1` `semantic_v2` 断言、归档 `reference_b` 的 AX JSON 与窗口 PNG 至 `evidence/ui/<check_id>/` 并合并写入 `ui_checks.json`（`metric: "UI"`）；同时将 `UI` 用例本身的验证日志写入 **`evidence/UI_suite/<case_id>/`**（与 `evidence/ui/<check_id>/` 物理隔离，避免 macOS APFS 默认大小写不敏感文件系统上的目录碰撞）。验证 `F1`–`D4` 时不开启 `GOLD_CAPTURE_UI_REF`，不改写 `ui_checks.json` 或 `evidence/ui/`。
   - **零脏日志与失败回滚**：仅当该指标全部用例在同一次 `validate` 中均为 `passed`（且 `pytest_exit_code == 0`、无 `execution_errors`）且（对 `--metric UI`）全部 UI 提取与严格校验均通过后，才原子写入确定路径的通过日志、`validation/<metric>.json`、`ui_checks.json` 与 `manifest.json` 并将该指标置为 `validated`；任一步失败则自动回滚，不残留损坏的 `validated` 状态或脏日志。
4. **`ui-checks`（显式导入或合并 UI 基准，可选）**：如已离线从 `reference_b` 采集好 AX JSON 与窗口 PNG，可用 `benchmark_gold.py ui-checks "$PROJECT_DIR" "$DOC"` 导入并校验 `ui_checks.json` 与 `evidence/ui/<check_id>/`（如传 `--reference "$APP_B"` 须为同一锁定 B）：
   - **合并与替换模式**：CLI 默认按 `check_id` 合并（等价 `--merge`，保留既有自动采证与其他检查点）；传 `--replace`（或 JSON 写 `"merge": false`）可替换非冻结检查点；配合 `--metric UI`（或其他指标）可限定仅操作单一指标范围。
   - **冻结保护与全局配置锁**：已冻结指标的 UI 检查点按既有归属自动保留，无论 `--merge`、`--replace` 还是 `--metric` 均禁止覆盖或移除；一旦任一指标处于 `frozen`，全局 `normalization` 与 `u2` 配置亦被锁定不可改写。
5. **`run`（草稿诊断或快速试跑，可选）**：支持用 `benchmark_gold.py run "$PROJECT_DIR" --metric F1 --inspect-draft` 或 `--metric UI --inspect-draft`（配合 `--case`、`--output`、`--cache`，始终绑定 B）快速定位单条用例问题；诊断结果不赋予正式通过资格。
6. **`freeze`、`check`、`status`、`export` 与 `reset-reference`**：
   - `freeze` 支持按单项冻结（`--metric M`，含 `--metric UI`）或整包冻结（省略 `--metric`）；须通过当前 B 锁版检查，且目标指标满足 `minimums`、具备匹配当前定义与 `reference_b` 的最新通过回执（冻结 `F2` 时核验 `F1` 至少已 `validated`/`frozen` 且 `f1_dependencies_sha256` 一致；冻结 `UI` 时额外要求 `ui_checks.json` 至少配置 1 个归属 `UI` 指标的检查点）。对于 GUI 应用，整包 `freeze` 强制要求已生成并验证/冻结 `UI` 套件（除非提供具体有效的 `ui_coverage_reason` 或 `gui_coverage_reason` 豁免）；纯 CLI/无头应用无需 `UI`。所有已配置通道（`F1`–`D4`，含已配置的 `UI`）全部冻结后 `manifest.status` 自动变为 `"frozen"`。
   - `check` 严格核验文件摘要、目录合法性、跨指标 `reference_b` 一致性、`F1 → F2` 依赖摘要、`ui_checks.json`、`ui_suite` 与 `project_binding`；`status` 返回只读 JSON 概览（含 `ui_suite` 与 `execution_coverage`）。
   - `export` 同样强制复核 B 锁版、`project_binding`、`reference_b`、数据接口契约一致性以及 GUI 应用的 `UI` 套件冻结/豁免门禁，仅打包 `manifest.json` 与 `manifest["files"]`，生成无历史膨胀、可独立分发的 ZIP 评测包。最终回复须分别说明修缮验收、B 回放和可选 Gold 冻结状态。
   - `reset-reference`：当已有 ≥2 项指标处于 `validated`/`frozen` 后重编了 `reference_b`（或需重新绑定修缮后的 B），单指标 `generate` 会因跨指标 `reference_b` 一致性被拦截；运行 `benchmark_gold.py reset-reference "$PROJECT_DIR" [--reference "$APP_B"] [--reason "..."] [--archive|--no-archive]`，默认将旧 `manifest.json`/`metrics/`/`validation/`/`evidence/`/`ui_checks.json` 归档至包外 `replica/gold-history/reference-reset/<uuid>/`（`--no-archive` 跳过归档），原子性地将全部指标（含 `UI`）降为 `draft`、清理旧验证与证据并统一重绑新版 `reference_b` 与 `project_binding`。

## 并发锁、不可变性与修订规则

- **串行独占锁**：`benchmark_gold.py` 使用 `<project>/.ax-skill/authoring.lock`，实际执行测试时（`validate`/`run`）与 `harness.py` 共用 `~/.benchmark-harness/active.lock`，严禁并发执行，每次运行独占桌面和对应测试实例。
- **六态统计与清理错误**：每条用例记录 `passed`、`failed`、`blocked`、`invalid`、`skipped` 或 `not_evaluated`，所有非 `passed` 项均计入分母；业务通过但清理出错时保留业务结果并单独报告 `execution_errors`（`validate` 仍要求零 `execution_errors` 才可通过）。
- **独立修订与版本演进**：单指标（含 `UI`）可独立重新 `generate`（旧版自动归档至包外 `replica/gold-history/<metric>/<uuid>/` 并仅定向失效受影响的 `F2`，修改 `UI` 永不使 `F1`–`D4` 失效，反之亦然），无需整包重跑；已冻结指标及其 UI 检查点不可原地篡改，业务指标 `minimums` 与 `UI` `minimums` 采用独立冻结锁，调整全局 `gui_coverage_reason`/`ui_coverage_reason`/`normalization`/`u2` 前须确保当前没有任何指标处于 `frozen`；重编 `reference_b` 后须换绑时使用 `benchmark_gold.py reset-reference`。

## 在 B 上回放并交付

```bash
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR" --metric UI
python3 "$SKILL_DIR/scripts/harness.py" verify "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" report "$RUN_DIR"
```

`RUN_DIR` 取本次 replay 输出。入口从锁版读取 B，接受已 validated/frozen 的用例。纳入用例满足当前 minimums 并在 B 上通过，交付测试源码、样例、依赖、公开契约、Gold、AX/PNG/反馈证据、回放记录及下述统一入口。S1 自动提取的覆盖边界及额外正文/关系断言见 [AX 说明](ax.md)。软件修缮、产品保持和测试回放分别验收；冻结/导出不增加后续执行阶段。

## 生成软件 C 的统一测试入口

交付测试程序时执行以下命令，目标使用新目录。将用例专用依赖和 D4 解析器的安装说明补充到包内 README。

```bash
python3 "$SKILL_DIR/scripts/package_tests.py" "$PROJECT_DIR" "$PROJECT_DIR/TestPackage"
```

独立测试包包含 `run_tests.py`、原版 `scripts/harness.py` 与 `scripts/benchmark_harness/`、依赖声明和 `benchmark_gold/`。Gold 按 `manifest.json` 及其 `files` 清单复制，保留用例、样例、公开接口契约和参考证据。封装不改变指标状态，不要求另行冻结、导出、重复回放或提供 C。

后续评测外部复刻版 **`C`** 时务必显式传 `--candidate "$CANDIDATE_APP"`。以下命令在测试包根目录执行，`run_tests.py` 调用 `harness.py test`。全量正式评测使用已冻结的 Gold。已验证尚未冻结的指标追加 `--allow-validated`，部分包通过 `--metric` 或 `--case` 选择已有用例。

```bash
python3 run_tests.py --candidate "$CANDIDATE_APP"
python3 run_tests.py --candidate "$CANDIDATE_APP" --metric F1 --metric D1
python3 run_tests.py --candidate "$CANDIDATE_APP" --metric UI --allow-validated
```

`harness.py test` 与 `harness.py blackbox run` 共用统一的 v2 分指标执行引擎（`metric_runner.execute_run`）。候选专用测试驱动、分指标统计、S1/U1/U2 自动评分及报告见[评测与报告](evaluation.md)。
