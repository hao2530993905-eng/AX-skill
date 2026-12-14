# 软件 AX 与接口完善 Skill

对现成开源 macOS 软件 **B** 做可测性改造：调查实际能力，完善 AX 与公开数据接口，验证并锁版，然后生成 F1/F2/D1/D3/D4 与 S1/U1/U2 的测试和 Gold。**软件修缮验收与 B 上真实测试回放分别通过并交付证据后结束**。随测试程序交付统一入口，按需评测候选软件 C。允许探索原软件的 AX 信息。测试与 Gold 在 B 上生成并验证。

只要应用存在持久化业务数据，无论原版 `A` 是否暴露此类接口，修缮后的 `B` 都必须提供公开的可编程数据访问接口，从持久化存储（数据库或磁盘文件等，排除内存/应用层缓存）读取已有记录、字段值和对象关系，并同步覆盖所有公开的写操作、设置（`settings`）、导出（`export`）与导入（`import`）CLI/API 入口，在项目根目录 `README.md` 写明调用方式。原版已有可调用接口时，复刻其接口与数据访问语义。否则在 `B` 中自行实现。详见 [数据接口的实现与验证](references/data.md)。

默认只构建、验证和交付 macOS 原生 `arm64` 版本，保留该目标上的业务行为、系统兼容性、字体等随包资源和其他发行规格。修缮期间[按改动影响安排构建与验证](SKILL.md#按改动影响安排构建与验证)，稳定后集中完成正式验收。

入口是 [SKILL.md](SKILL.md)。适用原生、Electron、WebView 和自绘界面；数据可以存储在数据库、文档文件或文档包中。

## 安装与调用

```bash
git clone https://github.com/hao2530993905-eng/AX-skill.git \
  ~/.codex/skills/software-ax-interface
```

向支持本地 Skill 的 Codex 提供 B 的源码目录、构建方法、应用路径和工作目录，例如：

> 使用 $software-ax-interface 调查并完善这个软件的 AX 与公开数据接口，生成八项指标的测试程序与 Gold，在 B 上真实回放通过后交付。源码在……，应用在……，测试工作目录在……。

只调查、只改造或继续现有 Gold 工作时，也可明确指定阶段。Skill 会按需要加载参考文档。

## 包含内容

- [指标与测试程序](references/metrics-and-test-programs.md)：八项指标分别验证什么，pytest 测试的结构、实际代码示例和通过条件。
- [AX 与数据接口定义](references/ax-and-data-interfaces.md)：两种接口各自暴露什么、如何使用、持久化与未保存状态的区别。
- 可测性调查、AX 改造、持久化接口、回归验证及测试交付流程。
- [两轮 AX 复核](references/ax-review.md)由 AI 直接对照截图与 AX 树检查覆盖和命名，再检查运行时角色、属性和动作。无需人工审批。
- `readiness.py`：校验契约与验证证据，绑定源码、构建和文件摘要；锁版过期时拒绝生产正式 Gold。
- `benchmark_gold.py` 和 [Benchmark Gold reference](references/benchmark-gold.md)：直接复制原 Skill，仅适配现成 B 的配置与锁版门禁；保留原 plan/generate/validate/ui-checks/run/check/status/reset-reference/freeze/export 流程、用例格式和 testkit。
- `harness.py replay PROJECT`：从项目锁版读取 B 路径，在 B 上隔离回放已验证测试，并输出 UI 结果和 HTML 报告。
- `package_tests.py PROJECT DESTINATION` 生成[独立测试包](references/benchmark-gold.md#生成软件-c-的统一测试入口)。在包根目录运行 `python3 run_tests.py --candidate "/Applications/C.app"`。已验证但未冻结时追加 `--allow-validated`。`harness.py test` 和 `harness.py blackbox run` 的用法见[评测与报告](references/evaluation.md)。
- 原 Skill 工具：AX/键鼠、截图、进程隔离、pytest、Gold、S1/U1/U2、报告器，以及补入的 `visual_diff.py`、`install_d4_tools.sh`；具体用法见 [工具清单](references/tools.md)。
- [AX/CUA 工具](references/ax-cua-tools.md)：原生 AX、Computer Use 插件或宿主 UI 工具、前后截图取证及正式 pytest 操作路径；原 `bootstrap.py` 已直接内嵌。

## 环境与验证

已采集的截图与 AX 快照可以离线对照。真实应用检查需要 macOS、图形登录会话、Xcode Command Line Tools，以及实际所需的辅助功能、事件注入和屏幕录制权限。

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[blackbox,dev]'
.venv/bin/python -m pytest -q
```

LPIPS 是可选依赖，完整三指标 U2 可安装 `.[visual]`；缺失时报告须说明实际使用指标。D4 根据文件类型增加真实解析器，不能把导出成功提示当作内容正确性。

自检验证的是本 Skill 的工具与门槛，不代表 WordCraft、GridCraft 或 DeckCraft 已经完成改造。目标软件的实际测试、Gold 和证据在调用本 Skill 的具体项目中生成。

## 来源与许可

基于 MIT 许可的 `replicate-macos-app` 派生。保留其可复用工具及原始版权，来源文件摘要与适配说明见 [UPSTREAM.json](UPSTREAM.json)，许可见 [LICENSE](LICENSE)。保留原版候选应用评测入口，B 的调查、改造和验证使用本 Skill 的工作流。无需原 Skill 安装目录。

默认五套业务指标数量为 250/80/150/150/40，另有独立 UI 套件 10 条，共 680 条；按原规则可用有具体理由的自定义数量。业务用例不采集 UI 检查点；UI 套件共同承载 S1/U1/U2。无适用能力的指标必须如实说明并交付部分包，不得以填充用例凑成完整结果。
