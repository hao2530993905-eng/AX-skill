---
name: software-ax-interface
description: 完善现成开源 macOS 软件 B 的 AX 与公开数据接口，生成 F1/F2/D1/D3/D4 及 S1/U1/U2 的测试程序和 Gold，在 B 上真实回放验证，交付统一测试入口，并按需通过 harness.py 对候选 App C 执行隔离 pytest 评测与报告生成。软件修缮与测试分别验收，修缮范围独立于测试选例和数量。适用于原生、Electron、WebView 和自绘软件，允许参考原软件的 AX 信息与数据接口。
---

# 软件 AX 与接口完善

输入是已有开源软件 **B 的源码、构建方式和可运行应用**。`B` 是修缮后验收的开源参考版（`reference_b`），`C` 是外部 Agent 基于 `B` 复刻得到的待评测候选版。

## 任务要求

本 Skill 完成两项工作：完善软件的 AX 与公开数据接口；生成测试程序和 Gold，并真实回放验证。

软件修缮依据目标软件的实际功能全面开展，独立于测试选例。用户指定的测试数量只约束测试程序数量。

AX 应为测试程序提供完整的界面操作信息：业务模块和交互控件具有明确、可区分的用途名称，提供适用的角色、层级、位置、内容、状态、支持的动作及属性可写能力。测试程序能够据此识别目标、判断是否支持 AXPress 等操作，并结合 AX、CUA、鼠标或键盘完成操作。

- **可编程数据访问接口（`B` 的公开交付契约）** 只要应用存在持久化业务数据，无论原版 `A` 是否暴露此类接口，修缮后的 `B` 都必须提供公开的可编程数据访问接口，从持久化存储（数据库或磁盘文件等，排除内存/应用层缓存）读取已有记录、字段值和对象关系，并同步覆盖所有公开的写操作、设置（`settings`）、导出（`export`）与导入（`import`）CLI/API 入口，在项目根目录 `README.md` 写明调用方式。原版已有可调用接口时，复刻其接口与数据访问语义。否则在 `B` 中自行实现。详细读取边界见 [D1、D3、D4 独立口径](references/benchmark-gold-spec.md#d1d3d4-独立口径)。

- **数据接口清单（`data-interfaces.json` 硬门禁）** 修缮 `B` 时，须在项目根目录维护符合 `schema_version: 1` 规范的 `data-interfaces.json`，完整声明 `interface_version`、公开 CLI/API 入口（`entrypoints`）、统一响应结构（`response_envelope`）、精确设置键（`settings_keys`）、导入/导出格式枚举（`format_enums`）以及全部读/写/设置/导出/导入接口（`interfaces`，含精确参数名、类型、默认值/枚举与返回字段）。纯无状态无持久化应用可显式声明 `not_applicable: true` 及具体原因。`readiness.py` 与 `benchmark_gold.py` 强制校验该文件，冻结/导出 Benchmark Gold 时自动锚定复制到 `benchmark_gold/data-interfaces.json`。完整契约格式见 [公开数据接口契约（`data-interfaces.json`）](references/benchmark-gold-spec.md#公开数据接口契约data-interfacesjson)。

- 编写 B 的 `data-interfaces.json` 时，按 [B 的公开接口交付说明](references/benchmark-gold-spec.md#b-的公开接口交付说明) 补充精确的调用入口、多步骤业务流程、兼容性要求和真实样例来源。

完成修缮验收后，再按用户约定的数量和指标生成正式测试。

开始工作时先读 [指标与测试程序](references/metrics-and-test-programs.md) 和 [AX 与数据接口的含义](references/ax-and-data-interfaces.md)，明确要验证什么、通过什么路径操作和断言，再调查目标 B。

## 核心边界

- **原软件参考与测试依据**：允许探索原软件，使用 BFS 或 DFS 搜索其 AX 信息，作为 B 的界面语义与操作信息对齐参考。正式测试预期和 Gold 仍以修缮验收后的 B 为准。
- **从证据确定缺口**：`AXUnknown` 是角色不明确；仍可有名称、值或动作。无名、无动作、不可读和功能缺失分别核查。单页 AX 报告只证明采集范围内的情况。接口先调查、调用并核实读取路径，不能预设不存在。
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
- **复核范围逐轮缩小。** 首次按任务范围排查遗漏，同时收集界面和运行时证据。以后每轮只跟进漏查项、未解决的问题、待确认的修复及其影响范围。已核实且未受影响的项退出复查。发现同类遗漏时沿共用实现补查相关入口，禁止因一次局部修复或进入锁版阶段就从头重查整个应用。详见[复查范围与结束条件](references/ax-review.md#复查范围与结束条件)。
- **合并构建。** 集中处理相关改动，优先增量构建受影响目标。只改测试或说明且应用输入未变时复用现有应用。正式构建、打包、签名和资源完整性核查集中在候选版本稳定后进行。仅当复现或验证某个问题确实依赖发行配置时，才提前执行相关步骤。
- **避免无效重复。** 恢复任务时沿用仍适用的结果。首次需要 [D4 解析工具](references/d4-metric.md) 时实查所需包和命令，环境变化或调用异常时只复查相关依赖。重复检查前明确要排除的风险或补充的证据。条件未变、结果已明确且没有新问题时停止重复，继续其他未完成项。
- **失败先定位。** 区分产品缺陷、测试假设错误和环境异常。先用最小复现核实原因，修正后优先复跑失败项与受影响路径。同一失败反复出现且没有新信息时改变诊断方法，无法核实的项目保留为未通过。
- **集中验收。** 仅在用户明确要求、风险确实覆盖全局或进入约定的最终验收时执行全量回归。正式交付时确认 AI 已亲自核对界面和运行时行为，并完成约定的锁版与回放。旧构建证据不可充当新构建的通过记录，绑定失效时按[验证与门槛](references/verification.md)重新验证。

### 阶段安排

每次只读取当前阶段需要的参考文档。用户已经明确授权改造和生成测试时，持续推进；只在缺失必要输入、超出授权范围或需要实际系统权限时请求协助，不沿用旧 Skill 的 A/B 人工确认流程。

| 阶段 | 工作与完成条件 | 按需阅读 |
| --- | --- | --- |
| 调查 | 记录 B 原始版本与发行规格基线，按上述目标架构隔离运行，盘点功能、流程、AX 状态、保存格式和已有接口，区分已验证、未核实、缺陷与不适用项 | [调查与范围](references/discovery.md)、[环境](references/environment.md) |
| 契约与改造 | 按真实功能补名称、角色、分区、内容、状态和动作；在 B 中实现可编程数据访问接口，维护 README、`data-interfaces.json` 与能力清单 | [AX](references/ax.md)、[数据接口](references/data.md)、[文件格式](references/contracts.md) |
| 验证与锁版 | 锁版前由 AI 亲自完成[两轮 AX 复核](references/ax-review.md)，先核对可见控件和命名，再核对运行时角色、属性和动作。修复缺陷并复查受影响区域。验证接口覆盖、产品规格、实际操作、UI 保存与磁盘读取、关闭重开、交互反馈和回归。证据绑定当前构建、源码、契约，执行 `readiness.py run-data-checks`，通过 `check` 与 `lock` | [两轮 AX 复核](references/ax-review.md)、[验证与门槛](references/verification.md) |
| 测试生成与 B 回放 | 按约定数量和指标设计独立用例；在锁定 B 上真实执行、断言并采集 AX/PNG/反馈；随 Gold 生成软件 C 的统一测试入口，软件修缮与测试回放两项验收通过后交付 | [指标与程序](references/metrics-and-test-programs.md)、[Gold 与 B 回放](references/benchmark-gold.md)、[用例格式与 testkit](references/benchmark-gold-spec.md) |

- **评测与报告**：用户要求基于 v2 Benchmark Gold，通过 `harness.py test` 或 `harness.py blackbox run` 评测基于 `B` 复刻的候选 App `C`（支持仅业务 `--metric F1`、仅 UI `--metric UI` 与全量 `F1`–`D4` + `UI` 三种模式；省略 `--candidate` 时默认回退 `reference_b`，也可显式传 `--candidate` 评测 `C` 或原版 `A` 跨实现抽检）并生成/核验报告时，读 [评测与报告](references/evaluation.md)。

## 工具入口

`SKILL_DIR` 为此文件所在目录；`PROJECT_DIR` 为本次改造证据与 Gold 的独立工作目录；`SOURCE_DIR` 为 B 源码；`APP_B` 为构建后的 B。使用绝对路径。原 Skill 的 AX/键鼠、截图、进程隔离、pytest、Gold、UI 评分与报告工具已内嵌，另包含截图测量和 D4 安装工具；入口、用途与迁移范围见 [工具清单](references/tools.md)。开始桌面操作前按 [原 Skill 的 AX/CUA 工具](references/ax-cua-tools.md) 检查原生 AX 与当前宿主 Computer Use 会话，并复用原 bootstrap.py 准备工具。无需安装旧 Skill。

```bash
python3 "$SKILL_DIR/scripts/readiness.py" init "$PROJECT_DIR" \
  --source "$SOURCE_DIR" --source-path src --source-path package.json --reference "$APP_B"
# 改造后按 references/ax-review.md 完成两轮 AI 复核，更新契约与证据后再锁版
python3 "$SKILL_DIR/scripts/readiness.py" inspect "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" run-data-checks "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" check "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" lock "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" plan "$PROJECT_DIR"
# 完成用例生成及各指标 validate 后，可进行最终 B 回放：
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR"
# 交付测试程序时生成独立测试包，目标为新目录
python3 "$SKILL_DIR/scripts/package_tests.py" "$PROJECT_DIR" "$PROJECT_DIR/TestPackage"
```

`src`、`package.json` 仅为示例；按项目实际结构登记所有业务源码、资源及构建配置输入。`init` 不创建假契约或假证据。`check` 失败就修复并重新验证；`lock` 只验证证据一致性，不能代替真实应用验证。改动构建、源码、契约或验证证据后旧锁失效，Gold 必须重新绑定并验证。

## 交付与完成标准

交付改造源码、构建方法与可运行应用；能力清单和问题处理记录；公开 AX/数据接口契约与调用说明；可执行测试源码、前置样例、依赖和[软件 C 的统一测试入口](references/benchmark-gold.md#生成软件-c-的统一测试入口)；绑定版本的 Gold、B 上真实通过记录和回放命令。

1. AX 验收由 AI 自主完成[两轮 AX 复核](references/ax-review.md)，无需人工确认。沿用逐轮积累的有效记录，逐个主要界面状态说明覆盖范围、缺陷、修复结果及证据。检查范围包含契约外的控件和属性，不能用自写审计脚本、契约校验或 S1 得分代替。业务模块及交互对象的含义明确，定位信息、状态和操作能力与真实界面一致。沿用已有操作验证，虚拟化内容可经导航到达并重新获取信息。

2. 数据接口验收时，通过 B 的公开接口实查已保存样本，核对业务记录、字段值和对象关系。逐项核对 `README.md`、`data-interfaces.json` 与公开读、写、设置、导出和导入入口的实际调用结果。

3. 测试：按约定数量生成独立测试和 Gold，在修缮后的软件上真实回放通过。

产品保持验收独立于测试回放验收。测试数量和所选用例不能缩小原有能力及交付规格的保持范围。

交付时分别报告软件修缮验收结果与测试回放结果，两项均通过后完成交付。冻结、导出是可选的交付封装，不增加后续执行阶段。

完整目标是 F1/F2/D1/D3/D4 与 S1/U1/U2。沿用原 Skill 最新默认最低数量：**F1 ≥250，F2 ≥80，D1 ≥150，D3 ≥150，D4 ≥40；独立 UI 套件 ≥10，默认合计至少 680 条独立用例**。UI 套件共同承载 S1/U1/U2，业务用例禁止调用 `capture_ui_checkpoint`；仅 `validate --metric UI` 自动采集 UI Gold。完整交付须满足当前 minimums 并在 B 上真实通过；数量不足时保留为部分结果。

数量按实际能力设计，禁止凑数、重复或虚构功能。沿用新版 minimums 调整理由、安全下限和业务/UI 独立冻结锁；界面断言使用 `ax.wait_for` 或 `wait_until`，F2 在真实 GUI 实例中连续操作，D1 包含真实 GUI 写入、退出重开和读盘核验；全部按 B 的实际能力设计。`data-interfaces.json` 随 Gold 绑定交付。详细数量、GUI 覆盖和数据用例要求见 [指标与测试程序](references/metrics-and-test-programs.md)、[Gold 流程](references/benchmark-gold.md) 和 [用例格式](references/benchmark-gold-spec.md)。某指标确实不适用时如实交付部分结果，不能填入空断言或无意义用例宣称八项完成。
