---
name: software-ax-interface
description: 完善现成开源 macOS 软件 B 的 AX 与公开数据接口，生成 F1/F2/D1/D3/D4 及 S1/U1/U2 的测试程序和 Gold，并在 B 上真实回放验证。适用于原生、Electron、WebView 和自绘软件的可测性改造；工作在 B 上回放通过并交付测试与证据时结束，无需原版 A。
---

# 软件 AX 与接口完善

输入是已有开源软件 **B 的源码、构建方式和可运行应用**。调查并完善其 AX 与公开数据接口，验证改造、锁定版本，然后生成测试程序、采集 Gold，并在 B 上真实回放通过。交付测试、Gold 和证据后本 Skill 的工作结束。测试程序用于后续对复刻软件 C 的测试。

开始工作时先读 [指标与测试程序](references/metrics-and-test-programs.md) 和 [AX 与数据接口的含义](references/ax-and-data-interfaces.md)，明确要验证什么、通过什么路径操作和断言，再调查目标 B。

## 核心边界

- **B 是唯一行为依据**：先记录改造前行为，再以验收锁版后的 B 为 Gold。无需调查、运行、比较原版 A；旧文件格式中的 `original_a: null` 仅用于兼容。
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
| 验证与锁版 | 实际验证 AX 操作、UI 保存与磁盘读取一致、关闭重开、交互反馈和回归；证据绑定当前构建、源码、契约；`readiness.py lock` 通过 | [验证与门槛](references/verification.md) |
| 测试生成与 B 回放 | 设计并实现独立用例；在锁定 B 上逐指标真实执行、断言并采集 AX/PNG/反馈；纳入用例全部通过，交付测试、Gold 与证据后结束 | [指标与程序](references/metrics-and-test-programs.md)、[Gold 与 B 回放](references/benchmark-gold.md)、[用例格式与 testkit](references/benchmark-gold-spec.md) |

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

交付改造源码、构建方法与可运行应用；能力清单和问题处理记录；公开 AX/数据接口契约与调用说明；可执行测试源码、前置样例和依赖；绑定版本的 Gold、B 上真实通过记录和回放命令。明确分别报告“改造与验证”“各指标在 B 上的回放结果”“未覆盖范围”，不得用 Skill 自测通过代替目标应用的验收。冻结、导出是可选的交付封装，不增加后续执行阶段。

完整目标是 F1/F2/D1/D3/D4 与 S1/U1/U2。直接沿用原 Skill 的默认最低数量：**F1 ≥100，F2 ≥40，D1 ≥40，D3 ≥40，D4 ≥40，合计至少 260 条独立用例**。S1/U1/U2 通过业务用例的 UI 检查点覆盖，原 Skill 未规定三者各自的独立最低条数。完整交付须满足当前 minimums 并在 B 上真实通过；数量不足时保留为部分结果。

数量按实际能力设计，禁止凑数、重复或虚构功能。沿用原 Skill 的调整机制：minimums 必须提供全部五项正整数，偏离默认值须填写非空 minimums_reason；某指标确实不适用时如实交付部分结果并说明格式限制，不能填入空断言或无意义用例宣称八项完成。详细规则见 [指标与测试程序](references/metrics-and-test-programs.md)、[Gold 流程](references/benchmark-gold.md) 和 [minimums 格式](references/benchmark-gold-spec.md)。
