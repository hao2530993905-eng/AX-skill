# 原 Skill 工具的复用与调用

本 Skill 直接内嵌原 `replicate-macos-app` 的 B 测试生产所需工具。共享运行代码保持原样，来源及 SHA-256 见 [UPSTREAM.json](../UPSTREAM.json)；仅入口适配现成 B 的锁版和回放范围。无需找到原 Skill 的安装路径。

## 已包含的工具

| 原工具/模块 | 在本 Skill 中的位置 | 用途与复用方式 |
| --- | --- | --- |
| AX 原生工具 | scripts/benchmark_harness/native/ax.swift | 原样复用，采集 macOS AX、执行 AX 动作、设置值、键鼠输入和导航 |
| CUA / Computer Use | 原 Skill 使用的 Computer Use 插件或宿主自带 UI 工具 | 复用其桌面操作路径，补充 AX 未覆盖的自绘、画布、拖拽和视觉交互；由当前宿主会话提供 |
| 插件与环境准备 | scripts/bootstrap.py | 原样复用 --check 和 --install；离线检查与 Computer Use 安装/启用提示，详见 [AX/CUA 工具](ax-cua-tools.md) |
| 键鼠辅助程序 | native/input.swift、testkit/verifier_helpers.py | 原样复用，正常键盘/鼠标事件、窗口与截图工具 |
| 进程和环境工具 | native/process.swift、native/environment.swift、macos.py | 原样复用，独立启动/清理实例、环境和权限检查、原生工具编译 |
| pytest testkit | testkit/plugin.py、ax_helpers.py、gold_bridge.py、metric_plugin.py | 原样复用，隔离 fixtures、AXHelper、当前应用路径、检查点采证和结果记录 |
| Gold 引擎 | metric_gold.py、metric_runner.py | 原样复用，定义校验、去重、逐例执行、B 验证、UI Gold、冻结、归档及导出 |
| UI 指标 | ui_scoring.py、rules.py | 原样复用，S1/U1/U2 提取和评分、角色组、规范化及依赖缺失标记 |
| 证据和报告 | core.py、report.py、assets/report.* | 原样复用，摘要、事件链、运行校验、HTML 证据报告 |
| 图像测量/差异 | scripts/visual_diff.py、common.py | 直接复用原图像实现和 common.py；命令适配为 B 截图诊断，移除旧 A/B AX 对齐入口 |
| D4 安装工具 | scripts/install_d4_tools.sh | 复用原安装流程和解析包清单；改为独立状态目录，移除旧项目绑定命令 |

`benchmark_gold.py` 直接复制原 Skill 脚本，仅替换现成 B 的上下文与门禁，保留原 CLI、生成、验证、UI 合并、状态与版本逻辑；`harness.py` 保留原评测命令并增加锁定 B 的 `replay`。`readiness.py run-data-checks` 通过 `data_validation.py` 调用登记 B 的公开接口并验证业务记录、字段和关系。`readiness.py` 和 `contracts.py` 核对契约与证据绑定。AX 质量按[两轮 AX 复核](ax-review.md)由 AI 直接判断。旧 A→B 复刻阶段不作为此项目的前提。

## 环境与原生 AX

原 Skill 的完整 AX/CUA 路径、当前会话检查、动作列表和前后取证见 [AX/CUA 工具](ax-cua-tools.md)。CUA 依赖宿主，内嵌的是原 Skill 的准备脚本与原生操作工具，不能用安装记录代替活动会话验证。

```bash
python3 "$SKILL_DIR/scripts/harness.py" doctor --cache "$PROJECT_DIR/.harness/bin"
"$PROJECT_DIR/.harness/bin/ax" dump "$BUNDLE_ID" --pid "$PID" \
  --max-depth 80 --max-nodes 10000 --out "$PROJECT_DIR/evidence/home.ax.json"
"$PROJECT_DIR/.harness/bin/ax" perform "$BUNDLE_ID" "$ELEMENT_PATH" --pid "$PID" --action AXPress
```

路径由本次 dump 或运行时语义查找取得，不能将一条固定路径推广为所有状态的定位方式。AXPress、set、key、type、click 是不同真实操作，按控件能力选择。工具选项以实际帮助输出为准；桌面操作遵循 [环境与隔离](environment.md)。

## 测试生成和 B 回放

```bash
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/inputs/F1.json" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" validate "$PROJECT_DIR" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/inputs/UI.json" --metric UI
python3 "$SKILL_DIR/scripts/benchmark_gold.py" validate "$PROJECT_DIR" --metric UI
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR" --metric F1 --metric UI
python3 "$SKILL_DIR/scripts/harness.py" verify "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" report "$RUN_DIR"
```

`validate` 是原引擎在 B 上的逐例真实执行与 Gold 采集；`replay` 使用相同引擎汇总回放已验证/冻结用例，应用路径从项目锁定 B 自动读取。`replay` 不接受替换被测应用的参数。`RUN_DIR` 取本轮输出中的 run。

`package_tests.py PROJECT DESTINATION` 生成[独立测试包](benchmark-gold.md#生成软件-c-的统一测试入口)。`harness.py test` 与 `harness.py blackbox run` 共用统一的 v2 分指标执行引擎，评测外部复刻版 **`C`** 时务必显式传 `--candidate "$CANDIDATE_APP"`。项目内与独立评测命令见[评测与报告](evaluation.md)。

## 图像工具

```bash
python3 "$SKILL_DIR/scripts/visual_diff.py" measure info "$WINDOW_PNG" --json
python3 "$SKILL_DIR/scripts/visual_diff.py" measure palette "$WINDOW_PNG" --json
python3 "$SKILL_DIR/scripts/visual_diff.py" compare "$B_BASELINE_PNG" "$B_REPLAY_PNG" \
  --out-dir "$PROJECT_DIR/evidence/visual-diff"
```

测量保留原工具的尺寸、颜色、边线、行列、内容区、裁剪与缩放能力；图像差异可输出 diff、并排和叠图，用于检查 B 改造或回放中的视觉变化。此诊断分数不是 U2 的 SSIM/LPIPS/PSNR，正式 U2 仍由原 ui_scoring 计算。

## D4 解析环境

需要原 Skill 的整套解析工具环境时运行：

```bash
bash "$SKILL_DIR/scripts/install_d4_tools.sh" --help
bash "$SKILL_DIR/scripts/install_d4_tools.sh"
# 需要完整 LPIPS 依赖时可加 --with-visual
```

该脚本在 Apple Silicon macOS 上通过 Homebrew/uv 准备 Python 3.12、原解析包及 ffmpeg/gdal/assimp/hdf5；会实际安装软件。默认状态目录为 `~/.local/share/software-ax-interface/d4-tools`，可用 AX_SKILL_STATE_DIR 覆盖。只需要部分格式时可在本次解释器按需准备相应解析器，不必运行整套安装。

安装脚本只记录路径，不证明解析器已经正确处理 B 的格式。读取 tools.json，使用其中 python 运行本 Skill 的 validate/replay，并对实际文件做解析和内容比较；失败时按 [D4 说明](d4-metric.md) 记录阻塞。
