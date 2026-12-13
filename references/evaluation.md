# 评测与报告（按需）

`A` 是可选原版，`B` 是修缮后已验收的开源参考版（`reference_b`，v2 Benchmark Gold 的权威 Ground Truth），`C` 是外部 Agent 基于 `B` 复刻的待评测候选版。本页是**按需加载分支**：在按 [Benchmark Gold](benchmark-gold.md) 生成、验证、按需冻结或导出v2 `metric-cases` Gold 后触发，支持项目内调用或脱离修缮项目独立评测任意候选 `C.app`（及可选的原版 `A` 跨实现抽检）。

- **自包含架构（`0.2.0`）**：评测引擎、原生 Swift 辅助程序（`native/{ax,environment,input,process}.swift`）、`testkit` 与 HTML 报告器均内嵌于 `scripts/harness.py` 与 `scripts/benchmark_harness/`；完整选项与 JSON 输出结构见 `harness.py <子命令> --help`（出错时向 stderr 输出 JSON）。
- **命令入口**：直接运行 `python3 "$SKILL_DIR/scripts/harness.py" ...`。使用独立测试包时，`SKILL_DIR` 指向包根目录，使用 `--gold "$SKILL_DIR/benchmark_gold"`。包内 `run_tests.py` 封装同一个 `test` 命令，详见 [统一测试入口](benchmark-gold.md#生成软件-c-的统一测试入口)。
- **Gold 契约**：五套业务/数据指标目录、独立 `UI` 套件（`--metric UI`、`evidence/UI_suite/`）、去重、`F1 → F2` 定向失效、`ui_checks.json` 与 `testkit` API 见 [Gold 用例格式与指标细则](benchmark-gold-spec.md)。

- **D4 解析与工具上报**：`D4` 的数据准备、解析工具、运行环境绑定（按需使用 `d4-tools` 解释器）及工具调用失败时的主动上报要求，见 [D4 的指标说明](d4-metric.md)。

## 默认候选规则（C = B）与路径约定

- **候选解析顺序**：在 `harness.py test` 与 `harness.py blackbox run` 中，按以下优先级确定待测应用：
  1. 显式传入 `--candidate PATH`：使用指定应用，记录 `candidate_source: "explicit_candidate"`。评测外部复刻版 **`C`** 时务必显式传 `--candidate "$CANDIDATE_APP"`。
  2. 省略 `--candidate` 且传入 `--project "$PROJECT_DIR"`，同时 `<project>/replica/app.json` 存在：读取 `replica.app_path` 作为默认候选（若 `app.json` 损坏或所指 `app_path` 不存在则直接报错；若省略 `replica.app_path` 则继续回退），记录 `candidate_source: "default_reference_b"`。
  3. 否则回退读取 `<gold>/manifest.json["reference_b"]["path"]`，记录 `candidate_source: "default_reference_b"`。
  4. 以上均不可用时报错，提示显式提供 `--candidate`。
- **关系标记与可选 `C = A` 跨实现抽检**：每次运行均在 `run.json` 与 `harness_run.json` 写入 `candidate_relation`（`{"reference_b": bool, "original_a": bool}`）。如需验证 Gold 测试未耦合 `B` 的私有控件 ID、私有路径或内部存储，可显式传 `--candidate "$APP_A"` 在原版 `A` 上执行可选跨实现抽检（修缮项目未登记 `original_a` 时该标记为 `false`；若原版 `A` 本身未提供可编程数据访问接口，依赖该接口的 `D1`/`D3` 用例抽检边界见 [D1、D3、D4 独立口径](benchmark-gold-spec.md#d1d3d4-独立口径)）。
- **`--project` 默认路径 vs 独立路径**：
  - 传入 `--project "$PROJECT_DIR"` 时：`--gold` 默认 `$PROJECT_DIR/benchmark_gold`；`--output` 默认 `$PROJECT_DIR/replica/work/harness/runs`（`test`）或 `$PROJECT_DIR/replica/work/harness/blackbox-runs`（`blackbox run`）；`--cache` 默认 `$PROJECT_DIR/replica/work/harness/bin`。
  - 省略 `--project` 独立运行时：须显式传 `--gold`（或 `gold-check` 位置参数）；`--output` 默认 `.harness/runs` / `.harness/blackbox-runs`，`--cache` 默认 `.harness/bin`。

## 前置检查：`doctor` 与 `gold-check`

```bash
python3 "$SKILL_DIR/scripts/harness.py" doctor --cache "$PROJECT_DIR/replica/work/harness/bin"
python3 "$SKILL_DIR/scripts/harness.py" gold-check --project "$PROJECT_DIR"
```

1. **`doctor [--cache DIR]`**：将统一原生辅助源码 `scripts/benchmark_harness/native/{ax,environment,input,process}.swift` 编译至 `--cache`，只读检查系统环境、辅助功能/事件注入/屏幕录制权限、桌面锁屏状态，以及可选 `[blackbox]`（`pytest`、`pytest-check`、`numpy`、`pillow`、`pyobjc`，内置 `numpy`/`pillow` 以保证跨机确定性 `U2` SSIM/PSNR）与 `[visual]`（可选 `lpips`/`torch`/`torchvision`）依赖就绪状态，不截图、不发送输入；当缺少 `[visual]` 时会醒目提示 `U2` 将进入 `lpips_missing` 降级模式及安装指引。
2. **`gold-check [GOLD_DIR] [--gold GOLD_DIR] [--project PROJECT_DIR] [--inspect-draft]`**：校验 v2 `MetricGold` 清单、全部受控文件摘要、五套业务指标目录与可选独立 `UI` 套件、`minimums`/`minimums_reason`/安全下限、`F1 → F2` 依赖摘要、AST 静态测试卫生与 GUI 覆盖门禁、`data-interfaces.json`（存在时强校验，历史 Gold 包缺省时向后兼容）、`ui_checks.json` 与验证状态，不启动任何 App。默认要求正式可评测状态；加 `--inspect-draft` 可只读检查草案结构，但不赋予正式评测资格。

修缮项目原有的 `gold-check PROJECT` 仍核对锁定 B 与项目绑定，允许检查草案。独立评测按上面的 `--gold` 或 `--project` 规则调用。

## 分指标评测执行（`test` 与 `blackbox`）

`harness.py test` 与 `harness.py blackbox run` 共用统一的 v2 分指标执行引擎（`metric_runner.execute_run`）：1 条用例 = 1 个独立 pytest 节点，在各自隔离的子进程中按用例 `timeout` 执行（子进程启用 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，显式加载 `benchmark_harness.testkit.plugin`、`benchmark_harness.metric_plugin`，并在检测到 `pytest-check` 时显式追加 `-p pytest_check.plugin`，确保 `check` fixture 与软断言正常生效、不会静默假通过），统一产出包含 `business`（严格仅统计 `F1`/`F2`/`D1`/`D3`/`D4`）、`ui_suite`（当执行了 `UI` 套件用例时产出）、`overall_status` 与 `ui_metrics`（`S1`/`U1`/`U2`）的 `Run` 目录并自动渲染 `report.html`。执行前确认 `bootstrap.py --check` 或 `harness.py doctor` 的 `blackbox.ready` 为 `true`（缺少 `pytest` 时命令会报错并给出 `uv sync --extra blackbox` / `pip install ".[blackbox]"` 提示，见 [环境与桌面](environment.md)）。

| 命令 | 产出目录与典型用途 |
| --- | --- |
| `harness.py test` | 写入 `<output>/run-<uuid>/` 并自动渲染 `report.html`，用于标准正式评测或可选 `C = A` 跨实现抽检 |
| `harness.py blackbox plan` | 校验 Gold 并向 stdout 输出目标清单 JSON（`catalogs`、`minimums`、`ui_suite`、`ui_checks` 等），供编写候选测试驱动参考 |
| `harness.py blackbox run` | 写入 `<output>/blackbox-<uuid>/` 并自动渲染 `report.html`，支持 `--results FILE` 直接落盘结果 JSON，并支持 `--tests DIR` 挂接候选专用测试驱动 |

```bash
python3 "$SKILL_DIR/scripts/harness.py" test --project "$PROJECT_DIR" --candidate "$CANDIDATE_APP"
python3 "$SKILL_DIR/scripts/harness.py" test --project "$PROJECT_DIR" --candidate "$CANDIDATE_APP" --metric F1 --metric D1
python3 "$SKILL_DIR/scripts/harness.py" test --project "$PROJECT_DIR" --candidate "$CANDIDATE_APP" --metric UI
python3 "$SKILL_DIR/scripts/harness.py" test --project "$PROJECT_DIR" --candidate "$APP_A" --allow-validated
python3 "$SKILL_DIR/scripts/harness.py" blackbox plan --project "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/harness.py" blackbox run --project "$PROJECT_DIR" --candidate "$CANDIDATE_APP" --metric UI
python3 "$SKILL_DIR/scripts/harness.py" blackbox run --project "$PROJECT_DIR" --candidate "$CANDIDATE_APP" --tests "$TESTS_DIR" --results "$PROJECT_DIR/replica/work/results.json"
```

- **三种运行模式与 CLI 退出码语义（Decision 3A）**：`--metric M`（`F1`/`F2`/`D1`/`D3`/`D4`/`UI`，可重复）与 `--case ID`（可重复）支持以下三种解耦模式：
  1. **仅 UI 模式（`--metric UI`）**：只运行独立 `UI` 套件；`business` 保持 `total: 0` / `status: "not_evaluated"`，`ui_suite` 独立记录 `UI` 用例执行汇总（`metric: "UI"`、`status`、`counts`、`total`、`pass_rate`、`cases`、`execution_errors`）并写入哈希链事件 `ui_suite_summary`，`overall_status == ui_suite["status"]`，`ui_metrics` 计算 `S1`/`U1`/`U2`。`report.html` 以 `data-run-mode="ui-only"` 渲染干净的“UI 套件与界面评分汇总”标题（不展示误导性的业务 `not_evaluated` 标题）。
  2. **仅业务模式（如 `--metric F1`、`--metric F1 --metric D1`）**：只运行所选业务指标（`F1`–`D4`）；仅用 `business.status` 表示业务结果，不产出 `ui_suite` 或 `overall_status`，且 `ui_checks.json` 中归属 `metric: "UI"` 的检查点按 `selected_metrics` 精确过滤，保证业务子集运行出现 **0 个未到达（`missing`）UI 检查点**；`report.html` 以 `data-run-mode="business-only"` 渲染且在无适用 UI 检查点时隐藏空 UI 卡片。
  3. **全量模式（同时省略 `--metric` 与 `--case`，或同时选中业务指标与 `UI`）**：当 Gold 包含 `metrics/UI.json` 时，全量正式运行强制核验并执行全部 5 项业务指标（`F1`–`D4`）+ `UI` 套件（未配置 `UI` 的 CLI/豁免/历史 Gold 核验并执行 5 项业务指标）；`business` 严格保持 5 项业务指标无污染统计，`ui_suite` 记录 `UI` 套件统计，`overall_status` 按严重度（`invalid > failed > blocked > skipped > passed`）合并已执行套件状态，`ui_metrics` 汇总 `S1`/`U1`/`U2`。
  - **CLI 退出码（Decision 3A）**：`harness.py test` 与 `harness.py blackbox run` 当且仅当已执行套件全部通过（`overall_execution_status(business, ui_suite) == "passed"`，即 `overall_status == "passed"`；仅 UI 运行只看 `ui_suite["status"] == "passed"`）时退出码为 **`0`**，否则为 `1`；**`S1`/`U1`/`U2` 定量界面得分保持非门禁属性**，不会导致 CLI 返回非零退出码。
  - **按用例反推**：仅传 `--case ID` 时自动按用例反推所需指标集合（含 `UI` 用例），仅要求所选指标满足 `minimums` 与正式状态，无需等待其他未选指标。
- **预冻结与草案模式**：
  - `--allow-validated`：允许对已通过 `reference_b` 验证（`validated`）但尚未 `freeze` 的指标（含 `UI`）执行评测（例如在冻结前先对原版 `A` 做跨实现自检）；该标记会完整透传并在 `run.json`、`harness_run.json` 及 `events.jsonl`（`run_started`）中锚定记录 `allow_validated: true`。
  - `--inspect-draft`：允许在草案阶段进行诊断运行，并在 `run.json`、`harness_run.json` 及 `events.jsonl`（`run_started`）中锚定标记 `inspect_draft: true`，结果不可冒充正式评测结论。
- **候选专用测试目录（`--tests DIR`）**：若候选 `C` 的界面控件布局与 `B` 不同，可在 `test` 或 `blackbox run` 中通过 `--tests DIR` 指定适配 `C` 的测试代码根目录（目录按 `<DIR>/<METRIC>/tests/...` 组织，支持 `<DIR>/UI/tests/...`，pytest 节点名须与 Gold 用例一一对应）。执行每条用例时，运行器会先将 Gold 内置 `suites/<METRIC>/`（**保留内置 `fixtures/` 资源**）复制到隔离工作区，再将 `--tests DIR` 的文件叠加覆盖到其上，并在运行元信息与事件日志中锚定 `tests_root`、`tests_root_sha256` 及逐例 `test_files` 摘要，业务目标与验收口径保持不变。
- **缓存与 pytest 透传**：`--cache DIR` 会注入为子进程环境变量 `HARNESS_CACHE_DIR` 供原生辅助程序复用；命令行末尾可通过 `-- PYTEST_ARGS...`（如 `-- -q`）向 pytest 透传参数，且实际传入的 `pytest_args` 会记录并锚定到运行元信息与完整性校验中。
- **六态统计、超时诊断与清理错误**：每条用例记录 `passed`、`failed`、`blocked`、`invalid`、`skipped` 或 `not_evaluated`，按 `通过数 ÷ 该指标总用例数` 统计通过率，所有非 `passed` 状态均保留在分母中（不得忽略 `skipped` 抬高通过率）。运行器会记录执行阶段标记并在子进程超时终止前输出线程堆栈诊断（连续多例超时时发出系统性卡死警告）；超时/异常记为 `invalid` 的用例其残留半截 UI 捕获文件不会污染运行级 UI 指标统计。若业务断言已通过但测试清理失败，保留业务结果并单独在 `execution_errors` 中列出。

## 界面自动评分指标（S1、U1、U2）

当 Gold 包包含 `ui_checks.json`（由 `benchmark_gold.py validate --metric UI` 从 `reference_b` 自动采集，或 `ui-checks` 显式导入；同时向后兼容历史 Gold 中归属 `F1`/`F2` 的检查点）且测试执行调用 `capture_ui_checkpoint` 时，`harness.py test` 与 `harness.py blackbox run` 均会自动收集候选 `C` 的 UI 证据（由 `metric_plugin` 持久化到单用例 `result.json` 的 `ui_captures` 与 `ui_results`），汇总计算 `ui_metrics` 写入 `harness_run.json`（由 `verify_run` 复算校验）并在 `report.html` 中渲染；同时 `testkit` 中的 `GoldContext` 暴露 `u2_config`、`get_ui_check`、`score_s1`、`score_u1`、`score_u2`、`reference_screenshots_dir` 供测试内联调用（不自动导致业务断言失败，也不决定 CLI 退出码）：

- **`S1`（界面语义结构，`semantic_v2`）**：采用 `schema_version: 2`、通过阈值 `0.85`。基于从 `reference_b` 提取的语义结构断言（无名 `window`/`dialog` 宏观面、按宏观作用域归组的命名交互控件 `min_count` 与 `enabled` 属性、无名主交互组件及各 `list` 语义 `item_count`，以 14 组 `ROLE_GROUPS`、`effective_role_group` 与 `normalize_label` 匹配，绝不含 `identifier`）校验 Candidate `C` 的 AX 树——自动排除所有被动 `AXStaticText` 节点（含 WKWebView 中附带 `AXShowMenu`/`AXPress`/`AXScrollToVisible` 动作的 DOM 文本节点），并对品牌词、随机存储路径键与 UUID 执行脱敏归一；节点断言采用单调下限 `actual >= min_count`（省略 `AXEnabled` 时对 `enabled: true` 默认为真），多列表 `item_count` 采用单调多重集匹配，输出断言命中率（0–1）与检查点通过率（`score >= 0.85` 通过）；`not_applicable` 与因上游用例失败而未到达（`missing`）的检查点均与实测均分分离统计，不再用 `0.0` 稀释实测得分。
- **`U1`（交互反馈，含 Decision 4 规则）**：`capture_ui_checkpoint` 默认 `window_ms=None`，仅在提供响应时延或动作前后状态转换字段（`response_ms`/`before_ax`/`state_changed`/`state_change_reason`）时启用 U1（启用后默认窗口 `2000` ms），从三项客观维度评分——响应时效（`response_ms <= window_ms`）、动作前后可观测状态反馈与采集稳定性（`capture_status == "ok"`）；瞬态动画或 toast 显式标 `transient: "not_measured"`；`not_applicable` 与未到达检查点不稀释实测均分。**Decision 4**：对于独立 `UI` 套件检查点（`metric == "UI"`），`U1` **绝不**从所属用例通过/失败状态反推 `business_predicates`，亦不接受无证据的单独 `state_changed=True`——必须提供真实 `before_ax`/`ax_snapshot` 语义差异、公开状态源差异（`before_sources`/`final_sources` 或多样本差异），或显式非空 `state_change_reason`（针对纯视觉/画布等非 AX 状态变化）；静态门禁同时禁止在测试中硬编码 `state_changed=True`。历史 Gold 中归属 `F1`–`D4` 的检查点继续保留 `business_predicates` 向后兼容回退。
- **`U2`（视觉相似度，`v1.0-three-metrics`）**：采用三项加权公式——**SSIM（0.35）/ LPIPS（0.35）/ PSNR（0.30）**，归一化为 `ssim: clip(x,0,1)`、`lpips: exp(-x/0.5)`、`psnr: clip((x-15)/30,0,1)`。`[blackbox]` 依赖组（`uv sync --extra blackbox` 或 `pip install ".[blackbox]"`）已包含 `numpy` 与 `pillow`（统一确定性双线性重采样，无需 PyTorch），保证跨机复核 SSIM/PSNR 一致；LPIPS 通过可选依赖组 `[visual]`（`lpips`/`torch`/`torchvision`，运行 `uv sync --extra visual` 或 `pip install ".[visual]"`）插拔接入，状态可通过 `harness.py doctor` 检查；未安装 LPIPS 时降级为 **SSIM 主导权重（SSIM 0.85 / PSNR 0.15）** 避免跨实现 1–2 px 字体/间距偏移引发 PSNR 误杀，并在 JSON 与 `report.html` 中显式标注 `lpips_missing`（徽章 `降级: lpips_missing`）。

## 报告、校验与并发约束

每次 `harness.py test` 或 `harness.py blackbox run` 均产出统一结构的 v2 `Run` 目录：

```text
<output>/<run-or-blackbox>-<uuid>/
├── run.json                    # schema_version=2, format="metric-cases", 候选身份、运行配置与总体 metrics 状态（overall_status）
├── events.jsonl                # 哈希链事件流（candidate_delivered / gold_snapshotted / run_started / case_executed / business_summary / ui_suite_summary? / ui_metrics_summary）
├── gold/                       # 只读且经校验的 Gold 快照（manifest.json + manifest["files"]）
├── cases/<case_id>/            # command.json, pytest.log, result.json, toolkit-results.json, launched_pids.json, ui/<check_id>/{ax.json,before_ax.json,window_*.png}
├── harness_run.json            # 完整业务汇总（metrics / business，仅 F1–D4）、可选独立 UI 套件汇总（ui_suite / overall_status）与界面评分汇总（ui_captures / ui_metrics）
└── report.html                 # 交互式本地评测报告（支持 ui-only / business-only / full 三模式渲染；test 与 blackbox run 均自动生成；harness.py report 可随时重渲染）
```

```bash
python3 "$SKILL_DIR/scripts/harness.py" verify "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" report "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" status "$RUN_DIR"
```

- **`verify RUN_DIR`**（`verify_run`）：逐项核验 `events.jsonl` 哈希链（`sha256` / `previous_sha256`）、所有事件引用的产物 SHA-256、`candidate_delivered` 匹配、`gold/` 快照与 `gold_files` 清单一致；通过 `run_started` 事件锚定并三方比对关键运行元信息（`mode`、`candidate_relation`、`selected_metrics`、`selected_cases`、`inspect_draft`、`allow_validated`、`pytest_args`、`tests_root`、`tests_root_sha256`、`gold_manifest_sha256`）；逐例强核对 `harness_run.json["results"][i]` 与经哈希锚定的 `cases/<id>/result.json` 一致，并严格限定候选 `ui_captures` 只能引用对应已哈希的 `cases/<id>/ui/` 子目录文件（禁止绝对路径、越界路径或指向 `gold/` 真值目录）；当 `run.json["state"] == "tested"` 时强制复算并比对 `business_summary`（严格仅计 `F1`–`D4`）、`ui_suite_summary`（当执行了 `UI` 套件用例时强制存在且与 `harness_run.json["ui_suite"]` 一致，未执行时禁止伪造）、`overall_status` 与 `run.json["metrics"]` 一致，存在 `gold/ui_checks.json` 时强制要求 `ui_metrics_summary` 非空并在严格矩阵与 `lpips_missing` 降级矩阵下独立复算比对。
- **`report RUN_DIR [--external-assets]`**：按本次执行范围自动切换三种渲染模式（`data-run-mode="ui-only" | "business-only" | "full"`）重新渲染 `report.html`——全量模式展示 5 张业务指标卡片（`F1`–`D4`）+ `UI 套件` 卡片（`data-metric="UI"`）+ 3 张界面指标卡片（`S1`/`U1`/`U2`，降级时显示 `降级: lpips_missing` 徽章）；仅 UI 模式展示“UI 套件与界面评分汇总”标题、`UI 套件` 卡片、`S1`/`U1`/`U2` 卡片与模式说明（不显示未运行的业务卡片与误导性的 `not_evaluated` 标题）；仅业务模式展示 5 张业务卡片并在无适用 UI 检查点时隐藏空 UI 卡片——同时保留逐例结果与日志、B/C 并排 UI 证据对照及 v2 事件时间线筛选，并向 stdout 输出包含 `path`、`integrity`、`business`、`ui_suite`（如适用）、`overall_status` 与 `ui_metrics` 的 JSON 摘要（`test` 与 `blackbox run` 结束时已自动生成）。**报告默认以自包含方式将捕获与参考截图内联编码为 base64 data URI**，将单个 `report.html` 单独移动、分享或离线打开时图片不会失效；如需改用相对路径外链以减小单文件体积，可附加 `--external-assets`。
- **`status RUN_DIR`**：返回该运行的 `run.json` 清单。
- **串行独占锁、实例隔离与孤儿进程回收**：`harness.py test`、`harness.py blackbox run` 与 `benchmark_gold.py validate` / `run` 共用 `~/.benchmark-harness/active.lock` 独占锁（`benchmark_gold.py` 另持 `<project>/.ax-skill/authoring.lock`），同一时间只允许执行一个验证或评测任务，**严禁并发执行**。启动候选应用前，运行器调用 `process.swift list` 执行**冲突已有实例检测**（同 `bundle_id` 或同 `.app` 路径已有实例运行时立即阻断，防止污染宿主机已打开的原版或工作实例），并在 GUI/AX 入口检查 `IOConsoleLocked`（锁屏时阻断，不阻断纯无头数据用例）。所有由 `launch_app`/`app_process` 启动的 `(pid, app_path, bundle_id)` 均会持久化写入用例目录的 `launched_pids.json`，用例结束、异常或超时终止进程组后自动兜底回收残留的 `NSWorkspace` 候选 `.app` 孤儿进程（并复核终止结果，清理失败计入 `execution_errors`）；窗口枚举支持非零层窗口回退（兼容菜单栏/浮窗 App），截图按窗口 ID 采集减少前景遮挡。桌面操作请同时遵守 [桌面操作与测试实例](environment.md)。
