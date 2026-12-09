# Benchmark Gold（v2 分指标测试包）

本页直接复制原 replicate-macos-app 的 benchmark-gold.md，保留原指标、生成、验证、UI 采集、版本与封装规则，仅适配现成 B 的接入及本 Skill 的结束边界。

- **Ground Truth**：现成开源软件 B 经本 Skill 改造、验证并锁版后是唯一 reference_b；测试预期和界面基准均在 B 上实际核实。
- **前置条件**：完成 [B 的验证与锁版](verification.md)。原 Skill 的 A→B 复刻阶段、delivered 状态和 A/B AX 对齐门禁，替换为本项目 .ax-skill 下的源码、构建、契约及真实验证证据绑定。
- **命令与接口**：直接复用原 benchmark_gold.py 的 plan/generate/validate/ui-checks/run/check/status/reset-reference/freeze/export；--reference 如提供必须是项目锁定 B。原 metric_gold、metric_runner、testkit 与 UI 评分代码保持原样。
- **完成边界**：纳入测试在 B 上真实回放通过，交付测试、Gold 和证据后结束。freeze/export 是可选交付封装。
- **用例格式**：[Gold 用例格式与指标细则](benchmark-gold-spec.md) 同样直接复用原 Skill，包括测试文件映射、独立 pytest 节点和 UI 检查点。

## 五套业务/数据指标 + 三项界面指标

分别独立生产 `F1`、`F2`、`D1`、`D3`、`D4` 五套用例目录（`metrics/<指标>.json` 与 `suites/<指标>/`），并按需采集 `S1`/`U1`/`U2` 界面基准（`ui_checks.json` 与 `evidence/ui/`）：

| 指标 | 默认最低数量 | 核心评测目标 |
| --- | ---: | --- |
| **`F1`** | 100 | 单项用户可见功能及具体业务结果 |
| **`F2`** | 40 | 由至少 2 个不同 `F1` 构成、在同一实例内连续执行的完整工作流 |
| **`D1`** | 40 | 保存、重开与适用异常恢复后的真实持久化业务数据 |
| **`D3`** | 40 | 唯一性、引用完整性、级联、取消/失败原子性与无关数据不变性 |
| **[`D4`](d4-metric.md)** | 40 | 外部数据传输前后的内容正确性（数据准备及解析比较要求见专门说明；URL Handler 等非数据传输交互归 `F1`） |

- **`D1`/`D3`/`D4` 数据访问与读取边界**：`D1`/`D3`（及无独立输出文件的 `D4` 接收端）须通过软件公开提供的可编程数据访问接口读取持久化存储中已提交的真实数据（排除进程内状态与应用层缓存）；接口契约与持久化读取边界见 [D1、D3、D4 独立口径](benchmark-gold-spec.md#d1d3d4-独立口径) 与 [D4 的指标说明](d4-metric.md)。
- **可配置 `minimums` 与冻结锁**：默认门槛为 `100/40/40/40/40`。若软件实际能力边界确实需要调整，可在输入 JSON 中提供覆盖全部 5 个键的正整数 `minimums` 及**必填非空 `minimums_reason`**；一旦任一指标处于 `frozen`，全局 `minimums`、`normalization` 与 `u2` 配置均锁定不可再修改。
- **单指标单节点隔离**：1 条用例只属于 1 个指标，对应 1 个未参数化的 pytest 节点，在独立子进程中执行；跨指标全局 `semantic_key` 去重拒绝改名、换标签或复制断言凑数，编写者同时须人工复核语义近似用例。
- **三项界面指标（`S1`/`U1`/`U2`）**：以 `reference_b` 的 AX 树、动作前后响应与无损窗口 PNG 为基准写入 `ui_checks.json`，供 B 回放时自动计算 `S1`（`semantic_v2`）、`U1`（交互反馈）与 `U2`（`v1.0-three-metrics`：SSIM/LPIPS/PSNR）。

## 执行流程

在每次 Shell 中先定义 SKILL_DIR、PROJECT_DIR 和 APP_B。使用已安装测试依赖的同一解释器直接调用原 Gold 入口，B 从 .ax-skill/project.json 解析：

```bash
python3 "$SKILL_DIR/scripts/benchmark_gold.py" plan "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-f1.json" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-f2.json" --metric F2
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-d1.json" --metric D1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-d3.json" --metric D3
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-d4.json" --metric D4
python3 "$SKILL_DIR/scripts/benchmark_gold.py" validate "$PROJECT_DIR" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" ui-checks "$PROJECT_DIR" "$PROJECT_DIR/replica/work/ui-checks.json" --metric F1 --merge
# B 上验证通过后，按需进行可选 freeze/export 封装：
python3 "$SKILL_DIR/scripts/benchmark_gold.py" freeze "$PROJECT_DIR" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" check "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" status "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" export "$PROJECT_DIR" "$PROJECT_DIR/replica/work/gold-v1.zip"
# 若重编 reference_b（尤其 ≥2 项指标已 validated/frozen）需统一重绑：
python3 "$SKILL_DIR/scripts/benchmark_gold.py" reset-reference "$PROJECT_DIR" --reason "重编 reference_b 后统一重绑"
```

1. **`plan`**：汇总当前 `manifest.json` 状态、`minimums` 缺口，以及项目中可参考的材料（`.ax-skill/project.json`、`testability/inventory.json`、`testability/verification.json`、`contracts/ax-contract.json`、`data-interfaces.json`），支持 `--metric M` 只看单项及 `--reference "$APP_B"` 显式绑定参考版。这些材料供设计用例参考，不要求硬编码旧探索 ID。
2. **`generate`**：校验目标指标输入 JSON 的结构、全局 ID 唯一性、跨指标 `semantic_key` 去重、`test` 未参数化 pytest AST 节点与 `minimums` 合法性（可传同一 B 的 `--reference "$APP_B"` 核对并写入 `reference_b` 与 `brand_tokens`）；将旧版指标归档到包外 `replica/gold-history/<metric>/<uuid>/`，清理旧 `validation/<metric>.json`、`evidence/<metric>/` 及该指标中已删除/重命名 `case_id` 对应的失效 UI 检查点，写入 `metrics/<metric>.json` 与 `suites/<metric>/` 并封存 `manifest.json`（默认 `version: "v1"`）。数量未达 `minimums` 时保留为 `draft` 供继续补全，不可冻结；若更新 `F1` 改动了 `F2` 引用的用例，自动将 `F2` 降级为 `draft` 并清除 `validation/F2.json` 与 `evidence/F2/`。
3. **`validate`（在 `reference_b` 上真机验证与 UI 采证）**：
   - 按 [桌面操作与测试实例](environment.md) 准备桌面并提醒用户暂勿操作键鼠。
   - 在隔离临时目录 `<project>/replica/work/gold-validation/metric-run-<uuid>/` 中逐例启动独立 pytest 子进程验证目标指标（默认解析项目锁定 B；显式核对时可传同一 B 的 `--reference "$APP_B"` 与 `--cache "$CACHE_DIR"`）。
   - **跨指标 `reference_b` 一致性**：一旦已有任一指标处于 `validated`/`frozen` 或存在 `project_binding`，所有指标必须针对完全相同的 `reference_b`（`app_sha256` 与 `bundle_id` 一致）验证。若重建了新版 `reference_b`，使用下方 `reset-reference` 统一重绑。
   - **`F2` 依赖摘要绑定**：验证 `F2` 时校验全部引用 `F1` 存在，并在 `validation/F2.json` 写入强制校验的 `f1_dependencies_sha256`（及溯源用的 `f1_definition_sha256`）。
   - **自动采集 UI 基准与原子提交**：测试内调用 `capture_ui_checkpoint(...)` 时，`validate`（启用 `GOLD_CAPTURE_UI_REF=1`）拒绝 `capture_status != "ok"` 的残缺采集，自动提取 `S1` `semantic_v2` 断言、归档 `reference_b` 的 AX JSON 与窗口 PNG 至 `evidence/ui/<check_id>/` 并合并写入 `ui_checks.json`（若本轮 0 捕获则同步清理该指标旧的自动采证条目）。
   - **零脏日志与失败回滚**：仅当该指标全部用例在同一次 `validate` 中均为 `passed`（且 `pytest_exit_code == 0`、无 `execution_errors`）且全部 UI 提取与严格校验均通过后，才原子写入确定路径的通过日志、`validation/<metric>.json`、`ui_checks.json` 与 `manifest.json` 并将该指标置为 `validated`；任一步失败则自动回滚，不残留损坏的 `validated` 状态或脏日志。
4. **`ui-checks`（显式导入或合并 UI 基准，可选）**：如已离线从 `reference_b` 采集好 AX JSON 与窗口 PNG，可用 `benchmark_gold.py ui-checks "$PROJECT_DIR" "$DOC"` 导入并校验 `ui_checks.json` 与 `evidence/ui/<check_id>/`（可显式传同一 B 的 `--reference "$APP_B"`）：
   - **合并与替换模式**：CLI 默认按 `check_id` 合并（等价 `--merge`，保留既有自动采证与其他检查点）；传 `--replace`（或 JSON 写 `"merge": false`）可替换非冻结检查点；配合 `--metric M` 可限定仅操作单一指标范围。
   - **冻结保护与全局配置锁**：已冻结指标的 UI 检查点按既有归属自动保留，无论 `--merge`、`--replace` 还是 `--metric` 均禁止覆盖或移除；一旦任一指标处于 `frozen`，全局 `normalization` 与 `u2` 配置亦被锁定不可改写。
5. **`run`（草稿诊断或快速试跑，可选）**：支持用 `benchmark_gold.py run "$PROJECT_DIR" --metric F1 --inspect-draft`（配合 `--case`、`--output`、`--cache`，目标始终是项目锁定 B）快速定位单条用例问题；诊断结果不赋予正式通过资格。
6. **`freeze`、`check`、`status`、`export` 与 `reset-reference`**：
   - `freeze` 支持按单项冻结（`--metric M`）或一次冻结全部五项（省略 `--metric`）；目标指标须通过 B 锁版检查并满足 `minimums`、具备匹配当前定义与 `reference_b` 的最新通过回执（冻结 `F2` 时同时核验 `F1` 至少已 `validated`/`frozen` 且 `f1_dependencies_sha256` 一致）。五项全部冻结后 `manifest.status` 自动变为 `"frozen"`。
   - `check` 严格核验文件摘要、目录合法性、跨指标 `reference_b` 一致性、`F1 → F2` 依赖摘要、`ui_checks.json` 与 `project_binding`；`status` 返回只读 JSON 概览。
   - `export` 同样强制复核 B 锁版、`project_binding` 与 `reference_b` 一致性，仅打包 `manifest.json` 与 `manifest["files"]`，生成无历史膨胀、可独立分发的 ZIP 评测包。最终回复须分别说明 B 上回放结果与可选 Gold 冻结状态。
   - `reset-reference`：当已有 ≥2 项指标处于 `validated`/`frozen` 后重编了 `reference_b`（或独立目录需更换 `reference_b`），单指标 `generate` 会因跨指标 `reference_b` 一致性被拦截；运行 `benchmark_gold.py reset-reference "$PROJECT_DIR" [--reference "$APP_B"] [--reason "..."] [--archive|--no-archive]`，默认将旧 `manifest.json`/`metrics/`/`validation/`/`evidence/`/`ui_checks.json` 归档至包外 `replica/gold-history/reference-reset/<uuid>/`（`--no-archive` 跳过归档），原子性地将全部指标降为 `draft`、清理旧验证与证据并统一重绑新版 `reference_b` 与 `project_binding`。

## 并发锁、不可变性与修订规则

- **串行独占锁**：`benchmark_gold.py` 使用 `<project>/.ax-skill/authoring.lock`，实际执行测试时（`validate`/`run`）与 `harness.py` 共用 `~/.benchmark-harness/active.lock`，严禁并发执行；原执行器的全局桌面锁继续生效。
- **六态统计与清理错误**：每条用例记录 `passed`、`failed`、`blocked`、`invalid`、`skipped` 或 `not_evaluated`，所有非 `passed` 项均计入分母；业务通过但清理出错时保留业务结果并单独报告 `execution_errors`（`validate` 仍要求零 `execution_errors` 才可通过）。
- **独立修订与版本演进**：单指标可独立重新 `generate`（旧版自动归档至包外 `replica/gold-history/<metric>/<uuid>/` 并仅定向失效受影响的 `F2`），无需整包重跑全部五项；已冻结指标及其 UI 检查点不可原地篡改，调整全局 `minimums`/`normalization`/`u2` 前须确保当前没有任何指标处于 `frozen`；重编 `reference_b` 后须换绑时使用 `benchmark_gold.py reset-reference`。

## B 回放通过后交付

validate 已在 B 上逐例真实回放并采集 Gold；需要汇总报告时，使用原执行器的 B 适配入口：

```bash
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/harness.py" verify "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" report "$RUN_DIR"
```

RUN_DIR 取本次 replay 输出。入口从锁版读取 B，接受已 validated/frozen 的用例，拒绝切换到其他应用。纳入用例满足当前 minimums 并在 B 上通过，交付测试源码、样例、依赖、Gold、AX/PNG/反馈证据和回放记录后结束。S1 自动提取的覆盖边界及额外正文/关系断言见 [AX 说明](ax.md)。
