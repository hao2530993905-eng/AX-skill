---
name: software-ax-interface
description: 完善现成开源 macOS 软件 B 的 AX 与公开数据接口，生成 F1/F2/D1/D3/D4 及 S1/U1/U2 的测试程序和 Gold，并在 B 上真实回放验证。软件修缮与测试分别验收，修缮范围独立于测试选例和数量。适用于原生、Electron、WebView 和自绘软件，允许参考原软件的 AX 信息与数据接口。
---

# 软件 AX 与接口完善

输入是已有开源软件 **B 的源码、构建方式和可运行应用**。测试程序用于后续对复刻软件 C 的测试。

## 任务要求

本 Skill 完成两项工作：完善软件的 AX 与公开数据接口；生成测试程序和 Gold，并真实回放验证。

软件修缮依据目标软件的实际功能全面开展，独立于测试选例。用户指定的测试数量只约束测试程序数量。

AX 应为测试程序提供完整的界面操作信息：业务模块和交互控件具有明确、可区分的用途名称，提供适用的角色、层级、位置、内容、状态、支持的动作及属性可写能力。测试程序能够据此识别目标、判断是否支持 AXPress 等操作，并结合 AX、CUA、鼠标或键盘完成操作。

数据接口应主要参考原软件的接口设计、数据表达及调用方式进行完善，覆盖 B 实际持久化的全部业务实体、字段、关系和资源引用。实际读取结果应与已保存数据一致，公开接口目录和调用说明应与实现一致。

完成修缮验收后，再按用户约定的数量和指标生成正式测试。

开始工作时先读 [指标与测试程序](references/metrics-and-test-programs.md) 和 [AX 与数据接口的含义](references/ax-and-data-interfaces.md)，明确要验证什么、通过什么路径操作和断言，再调查目标 B。

## 核心边界

- **原软件参考与测试依据**：允许探索原软件，使用 BFS 或 DFS 搜索其 AX 信息，作为 B 的界面语义与操作信息对齐参考。数据接口的完善主要参考原软件的接口、数据表达与读取方式。正式测试预期和 Gold 仍以修缮验收后的 B 为准。
- **从证据确定缺口**：`AXUnknown` 是角色不明确；仍可有名称、值或动作。无名、无动作、不可读和功能缺失分别核查。单页 AX 报告只证明采集范围内的情况。接口先调查、调用并核实读取路径，不能预设不存在。
- **完善真实能力**：补充用户可用的语义与接口，保持业务行为及视觉设计；涉及保存逻辑、业务规则或文件格式的实际变化，单列问题、记录变更并回归后再纳入基准。不能为测试虚构返回值、附加测试专用状态或绕过业务逻辑。
- **两类观测各有职责**：AX 暴露可操作的界面、当前内容和交互状态；数据接口读取真实业务实体及关系。D1/D3 的正式数据断言读取已提交的磁盘数据；未保存内容与内存状态须显式区分。数据库、文件、文档包均可。
- **公开且可复用**：README、AX 契约、`data-interfaces.json` 随软件和测试交付。正式测试只依赖公开契约、正常界面与外部产物；通过运行时 `app_path` 发现应用入口，不导入 B 私有源码、读取私有 SQL 或固定开发机路径。
- **真实执行**：AX 动作、键盘和鼠标按需要选择，不强制把 AXPress 转成坐标点击。界面功能测试执行正常 UI 路径；接口可准备前置数据和验证结果。缺少可验证结果的脚本不能被标为通过。

## 工作流

每次只读取当前阶段需要的参考文档。用户已经明确授权改造和生成测试时，持续推进；只在缺失必要输入、超出授权范围或需要实际系统权限时请求协助，不沿用旧 Skill 的 A/B 人工确认流程。

| 阶段 | 工作与完成条件 | 按需阅读 |
| --- | --- | --- |
| 调查 | 构建并隔离运行 B；盘点功能、流程、AX 状态、保存格式和已有接口；区分已验证、未核实、缺陷与不适用项 | [调查与范围](references/discovery.md)、[环境](references/environment.md) |
| 契约与改造 | 按真实功能补名称、角色、分区、内容、状态和动作；完善公开数据接口；维护契约与能力清单 | [AX](references/ax.md)、[数据接口](references/data.md)、[文件格式](references/contracts.md) |
| 验证与锁版 | 按实际功能盘点验收 AX 操作信息和数据接口覆盖，实际验证操作、UI 保存与磁盘读取一致、关闭重开、交互反馈和回归；证据绑定当前构建、源码、契约；`readiness.py lock` 通过 | [验证与门槛](references/verification.md) |
| 测试生成与 B 回放 | 按约定数量和指标设计独立用例；在锁定 B 上真实执行、断言并采集 AX/PNG/反馈；软件修缮与测试回放两项验收通过后交付 | [指标与程序](references/metrics-and-test-programs.md)、[Gold 与 B 回放](references/benchmark-gold.md)、[用例格式与 testkit](references/benchmark-gold-spec.md) |

## 工具入口

`SKILL_DIR` 为此文件所在目录；`PROJECT_DIR` 为本次改造证据与 Gold 的独立工作目录；`SOURCE_DIR` 为 B 源码；`APP_B` 为构建后的 B。使用绝对路径。原 Skill 的 AX/键鼠、截图、进程隔离、pytest、Gold、UI 评分与报告工具已内嵌，另包含截图测量和 D4 安装工具；入口、用途与迁移范围见 [工具清单](references/tools.md)。开始桌面操作前按 [原 Skill 的 AX/CUA 工具](references/ax-cua-tools.md) 检查原生 AX 与当前宿主 Computer Use 会话，并复用原 bootstrap.py 准备工具。无需安装旧 Skill。

```bash
python3 "$SKILL_DIR/scripts/readiness.py" init "$PROJECT_DIR" \
  --source "$SOURCE_DIR" --source-path src --source-path package.json --reference "$APP_B"
python3 "$SKILL_DIR/scripts/ax_audit.py" "$PROJECT_DIR/evidence/home.ax.json"
python3 "$SKILL_DIR/scripts/readiness.py" inspect "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" check "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" lock "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" plan "$PROJECT_DIR"
# 完成用例生成及各指标 validate 后，可进行最终 B 回放：
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR"
```

`src`、`package.json` 仅为示例；按项目实际结构登记所有业务源码、资源及构建配置输入。`init` 不创建假契约或假证据。`check` 失败就修复并重新验证；`lock` 只验证证据一致性，不能代替真实应用验证。改动构建、源码、契约或验证证据后旧锁失效，Gold 必须重新绑定并验证。

## 交付与完成标准

交付改造源码、构建方法与可运行应用；能力清单和问题处理记录；公开 AX/数据接口契约与调用说明；可执行测试源码、前置样例和依赖；绑定版本的 Gold、B 上真实通过记录和回放命令。

1. AX：已盘点软件的实际功能入口和主要界面状态；业务模块及交互对象的含义明确，定位信息、状态和操作能力与真实界面一致。通过实际操作验证目标可定位、操作可完成、结果可观察。虚拟化内容可经导航到达并重新获取信息。

2. 数据接口：已完成实际持久化数据范围的盘点和覆盖验证；读取结果与保存内容一致，已确认的读取缺陷已修复，全部公开接口均有准确的目录和调用说明。修缮验收独立于正式测试的选例和数量。

3. 测试：按约定数量生成独立测试和 Gold，在修缮后的软件上真实回放通过。

交付时分别报告软件修缮验收结果与测试回放结果，两项均通过后完成交付。冻结、导出是可选的交付封装，不增加后续执行阶段。

完整目标是 F1/F2/D1/D3/D4 与 S1/U1/U2。直接沿用原 Skill 的默认最低数量：**F1 ≥100，F2 ≥40，D1 ≥40，D3 ≥40，D4 ≥40，合计至少 260 条独立用例**。S1/U1/U2 通过业务用例的 UI 检查点覆盖，原 Skill 未规定三者各自的独立最低条数。完整交付须满足当前 minimums 并在 B 上真实通过；数量不足时保留为部分结果。

数量按实际能力设计，禁止凑数、重复或虚构功能。沿用原 Skill 的调整机制：minimums 必须提供全部五项正整数，偏离默认值须填写非空 minimums_reason；某指标确实不适用时如实交付部分结果并说明格式限制，不能填入空断言或无意义用例宣称八项完成。详细规则见 [指标与测试程序](references/metrics-and-test-programs.md)、[Gold 流程](references/benchmark-gold.md) 和 [minimums 格式](references/benchmark-gold-spec.md)。
