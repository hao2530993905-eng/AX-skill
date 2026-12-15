---
name: software-ax-interface
description: 完善现成开源 macOS 软件 B 的 AX 与公开数据接口，生成 F1/F2/D1/D3/D4 及 S1/U1/U2 的测试程序和 Gold，在 B 上真实回放验证，交付统一测试入口，并按需通过 harness.py 对候选 App C 执行隔离 pytest 评测与报告生成。软件修缮与测试分别验收，修缮范围独立于测试选例和数量。适用于原生、Electron、WebView 和自绘软件，允许参考原软件的 AX 信息与数据接口。
---

# 软件 AX 与接口完善

输入是已有开源软件 **B 的源码、构建方式和可运行应用**。`B` 是修缮后验收的开源参考版（`reference_b`），`C` 是外部 Agent 基于 `B` 复刻得到的待评测候选版。

## 任务要求

本 Skill 完成两项工作：完善软件的 AX 与公开数据接口；生成测试程序和 Gold，并真实回放验证。

软件修缮依据目标软件的实际功能全面开展，独立于测试选例。用户指定的测试数量只约束测试程序数量。

按 [AX 规范](references/ax.md) 优先让交互控件用途明确、可定位、可操作，能读取必要状态。有持久化业务数据的 B 必须实现[公开数据接口](references/data.md)，并交付 `data-interfaces.json`。

完成修缮验收后，再按用户约定的数量和指标生成正式测试。

## 核心边界

- **原软件参考与测试依据**：允许探索原软件，使用 BFS 或 DFS 搜索其 AX 信息，作为 B 的界面语义与操作信息对齐参考。正式测试预期和 Gold 仍以修缮验收后的 B 为准。
- 依据实际界面和[接口语义](references/ax-and-data-interfaces.md)判断缺口。单页 AX 快照只证明采集范围内的情况。
- **完善真实能力**：补充用户可用的语义与接口，保持业务行为及视觉设计；涉及保存逻辑、业务规则或文件格式的实际变化，单列问题、记录变更并回归后再纳入基准。不能为测试虚构返回值、附加测试专用状态或绕过业务逻辑。
- **两类观测各有职责**：AX 暴露可操作的界面、当前内容和交互状态；D1/D3 通过 B 的公开接口读取已提交的业务记录、字段值和对象关系。D4 核对实际传输内容。
- **公开且可复用**：README、AX 契约、`data-interfaces.json` 随软件和测试交付。正式测试只依赖公开契约、正常界面与外部产物；通过运行时 `app_path` 发现应用入口，不导入 B 私有源码、读取私有 SQL 或固定开发机路径。
- **真实执行**：AX 动作、键盘和鼠标按需要选择，不强制把 AXPress 转成坐标点击。界面功能测试执行正常 UI 路径；接口可准备前置数据和验证结果。缺少可验证结果的脚本不能被标为通过。

### 改造范围与产品保持

本任务只完善目标软件 B 的 AX、公开数据接口，以及必要的测试和说明。采用最小必要改动，保留原有业务实现与产品规格。基线是本次选用 B 的原始版本与发行规格。

**架构范围**：除非用户明确指定其他目标，开发、验证和最终交付均只要求 macOS Apple Silicon 原生 `arm64`。即使原包为 Universal，也只构建和验收 `arm64`，不编译或测试 Intel（`x86_64`），不合并 Universal 包。优先通过构建参数选择目标，保留源码中已有的其他架构支持和原始发行包。交付时如实说明架构范围。

除用户明确授权的变化外，必须保持：

- 原有功能、业务规则、操作流程、默认行为和视觉效果。
- 数据内容、保存格式、导入导出能力及兼容性。
- 目标架构上的系统版本兼容性和运行方式。
- 字体、图片、模板、语言包、插件及其他随软件提供的资源。
- 原有应用集成、文件关联、权限配置及发行能力。

上述列举并非穷尽。任何超出 AX 与数据接口修缮范围、可能影响用户使用或交付规格的变化，都应视为范围外变更。

不得为了方便构建、通过测试、减少体积或降低实现成本，自行删除资源、裁剪能力、替换业务实现、降低目标架构上的兼容性，或用系统回退、占位实现和固定返回值代替原有能力。不得主动升级、降级或替换与修缮无关的依赖。

开始改造前，记录 B 的源码版本、原始发行包、构建配置及主要交付规格，作为验收基线。保留原始软件与样例数据；参考软件 A、原始发行包和用户真实数据只读使用，修改与验证在独立副本中进行。

如果必要修缮确实要求改变业务行为、存储方式、依赖或交付规格，应先说明原因、影响和可选方案，获得用户明确授权后再实施。构建环境受限不构成自动降级授权；未经授权的降级产物不能作为完整交付。

交付前，除验证 AX、接口与测试回放外，还须对照基线核查功能、兼容性、构建规格和资源完整性。发现意外变化应恢复并重新验证。交付说明须列明实际变更、验证结果及仍未核实的差异；不能仅凭测试通过就宣称与原发行包同规格。

## 工作流

### 按改动影响安排构建与验证

- **先确定风险。** 根据改动涉及的行为、共享依赖和调用路径选择能验证预期结果的最小检查集。直接复查受影响的界面、AX 状态或数据结果，覆盖相关调用方。只有影响跨模块、边界不清或发现关联异常时才逐步扩大回归范围。局部修复不触发无关套件或全套验收。
- 由 AI 亲自[查漏并逐轮缩小复查范围](references/ax-review.md#复查范围与结束条件)。
- **合并构建。** 集中处理相关改动，优先增量构建受影响目标。只改测试或说明且应用输入未变时复用现有应用。正式构建、打包、签名和资源完整性核查集中在候选版本稳定后进行。仅当复现或验证某个问题确实依赖发行配置时，才提前执行相关步骤。
- **避免无效重复。** 恢复任务时沿用仍适用的结果。首次需要 [D4 解析工具](references/d4-metric.md) 时实查所需包和命令，环境变化或调用异常时只复查相关依赖。重复检查前明确要排除的风险或补充的证据。条件未变、结果已明确且没有新问题时停止重复，继续其他未完成项。
- **失败先定位。** 区分产品缺陷、测试假设错误和环境异常。先用最小复现核实原因，修正后优先复跑失败项与受影响路径。同一失败反复出现且没有新信息时改变诊断方法，无法核实的项目保留为未通过。
- **集中验收。** 仅在用户明确要求、风险确实覆盖全局或进入约定的最终验收时执行全量回归。旧构建证据不可充当新构建的通过记录。

### 阶段安排

每次只读取当前阶段需要的参考文档。用户已经明确授权改造和生成测试时，持续推进；只在缺失必要输入、超出授权范围或需要实际系统权限时请求协助，不沿用旧 Skill 的 A/B 人工确认流程。

| 阶段 | 工作与完成条件 | 按需阅读 |
| --- | --- | --- |
| 调查 | 隔离运行 B，盘点真实功能与已有接口 | [调查与范围](references/discovery.md)、[环境](references/environment.md) |
| 契约与改造 | 补齐缺口，更新契约与能力清单，只验证改动涉及的路径 | [AX](references/ax.md)、[数据接口](references/data.md)、[文件格式](references/contracts.md) |
| 验证与锁版 | 验收稳定版本，绑定当前构建、源码、契约与证据 | [AX 复核](references/ax-review.md)、[验证与门槛](references/verification.md) |
| 测试生成与 B 回放 | 按约定数量和指标设计独立用例；在锁定 B 上真实执行、断言并采集 AX/PNG/反馈；随 Gold 生成软件 C 的统一测试入口，软件修缮与测试回放两项验收通过后交付 | [指标与程序](references/metrics-and-test-programs.md)、[Gold 与 B 回放](references/benchmark-gold.md)、[用例格式与 testkit](references/benchmark-gold-spec.md) |

- **评测与报告**：用户要求基于 v2 Benchmark Gold，通过 `harness.py test` 或 `harness.py blackbox run` 评测基于 `B` 复刻的候选 App `C`（支持仅业务 `--metric F1`、仅 UI `--metric UI` 与全量 `F1`–`D4` + `UI` 三种模式；省略 `--candidate` 时默认回退 `reference_b`，也可显式传 `--candidate` 评测 `C` 或原版 `A` 跨实现抽检）并生成/核验报告时，读 [评测与报告](references/evaluation.md)。

## 工具入口

`SKILL_DIR` 为此文件所在目录；`PROJECT_DIR` 为本次改造证据与 Gold 的独立工作目录；`SOURCE_DIR` 为 B 源码；`APP_B` 为构建后的 B。使用绝对路径。原 Skill 的 AX/键鼠、截图、进程隔离、pytest、Gold、UI 评分与报告工具已内嵌，另包含截图测量和 D4 安装工具；入口、用途与迁移范围见 [工具清单](references/tools.md)。开始桌面操作前按 [原 Skill 的 AX/CUA 工具](references/ax-cua-tools.md) 检查原生 AX 与当前宿主 Computer Use 会话，并复用原 bootstrap.py 准备工具。无需安装旧 Skill。

```bash
python3 "$SKILL_DIR/scripts/readiness.py" init "$PROJECT_DIR" \
  --source "$SOURCE_DIR" --source-path src --source-path package.json --reference "$APP_B"
# 稳定版本完成复核后，按 references/verification.md 登记证据
python3 "$SKILL_DIR/scripts/readiness.py" inspect "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" run-data-checks "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" lock "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" plan "$PROJECT_DIR"
# 完成用例生成及各指标 validate 后，可进行最终 B 回放：
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR"
# 交付测试程序时生成独立测试包，目标为新目录
python3 "$SKILL_DIR/scripts/package_tests.py" "$PROJECT_DIR" "$PROJECT_DIR/TestPackage"
```

`src`、`package.json` 仅为示例，按项目结构登记所有业务源码、资源及构建配置输入。改动构建、源码、契约或验证证据后旧锁失效，Gold 必须重新绑定并验证。

## 交付与完成标准

交付改造源码、构建方法与可运行应用；能力清单和问题处理记录；公开 AX/数据接口契约与调用说明；可执行测试源码、前置样例、依赖和[软件 C 的统一测试入口](references/benchmark-gold.md#生成软件-c-的统一测试入口)；绑定版本的 Gold、B 上真实通过记录和回放命令。

1. AX 验收符合[复查结束条件](references/ax-review.md#复查范围与结束条件)。
2. 数据接口通过[机器数据验证](references/data.md#机器数据验证)。
3. 测试：按约定数量生成独立测试和 Gold，在修缮后的软件上真实回放通过。

产品保持验收独立于测试回放验收。测试数量和所选用例不能缩小原有能力及交付规格的保持范围。

交付时分别报告软件修缮验收结果与测试回放结果，两项均通过后完成交付。冻结、导出是可选的交付封装，不增加后续执行阶段。

完整目标是 F1/F2/D1/D3/D4 与 S1/U1/U2。沿用原 Skill 最新默认最低数量：**F1 ≥250，F2 ≥80，D1 ≥150，D3 ≥150，D4 ≥40；独立 UI 套件 ≥10，默认合计至少 680 条独立用例**。UI 套件共同承载 S1/U1/U2，业务用例禁止调用 `capture_ui_checkpoint`；仅 `validate --metric UI` 自动采集 UI Gold。完整交付须满足当前 minimums 并在 B 上真实通过；数量不足时保留为部分结果。

数量按实际能力设计，禁止凑数、重复或虚构功能。沿用新版 minimums 调整理由、安全下限和业务/UI 独立冻结锁；界面断言使用 `ax.wait_for` 或 `wait_until`，F2 在真实 GUI 实例中连续操作，D1 包含真实 GUI 写入、退出重开和读盘核验；全部按 B 的实际能力设计。`data-interfaces.json` 随 Gold 绑定交付。详细数量、GUI 覆盖和数据用例要求见 [指标与测试程序](references/metrics-and-test-programs.md)、[Gold 流程](references/benchmark-gold.md) 和 [用例格式](references/benchmark-gold-spec.md)。某指标确实不适用时如实交付部分结果，不能填入空断言或无意义用例宣称八项完成。
