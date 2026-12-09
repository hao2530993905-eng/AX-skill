# 原 Skill 的 AX 与 CUA 工具

本页复用原 Skill 的 environment.md、exploration.md 和 macos-craft.md 中的工具准备、会话判断、动作与取证方法，目标统一为当前 B。对应源码及摘要记录在 UPSTREAM.json。

## 实际工具与来源

| 工具 | 原 Skill 的用途 | 本 Skill 的入口 |
| --- | --- | --- |
| AX | 发现窗口、菜单、控件属性并优先执行语义操作 | 原样内嵌 native/ax.swift；通过 harness.py doctor 编译 |
| 桌面操作（Computer Use / CUA） | 补充 AX 未覆盖的自绘、画布、拖拽与视觉交互 | Codex Computer Use 插件或宿主自带 UI 工具；由当前活动会话提供 |
| 原生窗口截图 | ScreenCaptureKit 采集目标窗口，原探索采集为 JPEG 95 | 原样内嵌 ax.swift 的 dump --capture-dir |
| 正式 UI 无损截图 | pytest 检查点的窗口 PNG | 原样内嵌 testkit/verifier_helpers.py 的 capture_window_screenshot |
| 工具与插件准备 | 离线检查本地环境，按需准备 Computer Use 插件 | 原样复用 scripts/bootstrap.py |
| 可回放的 AX/键鼠 | 定位、动作、正常键盘/鼠标事件和截图 | 原样复用 AXHelper、verifier_helpers 和原生 input.swift |
| 实例隔离 | 启动、识别和清理本次测试实例 | 原样内嵌 process.swift，以及 pytest 的 launch_app/ax_for fixtures |

当前所依据的原 Skill 没有标注 RecreationWorld 来源，也没有同名 AX/CUA 工具包；因此这里按其实际源码和 Computer Use 依赖记录来源。CUA 是宿主提供的工具能力，不能把一份说明文档或 bootstrap 安装记录当作已经打包了宿主插件实现。

## 准备与会话状态

沿用原 Skill 命令：

```bash
python3 "$SKILL_DIR/scripts/bootstrap.py" --check
python3 "$SKILL_DIR/scripts/bootstrap.py" --install
python3 "$SKILL_DIR/scripts/harness.py" doctor --cache "$PROJECT_DIR/.harness/bin"
```

- **--check**：只读离线探测系统、架构、Python、本地 CLI、Swift、权限和可选 blackbox/visual 依赖；不联网，插件状态记为 unchecked。
- **--install**：检测到 codex CLI 时尝试检查并安装 Computer Use 插件；需要手动启用或 CLI 不支持时在 user_actions 中报告。没有 codex CLI 时跳过插件，使用宿主自带桌面能力。此命令会安装插件并写入安装记录，只在需要准备环境时执行。
- **会话态**：安装成功不代表当前会话已加载插件。先检查当前会话实际可用工具，再使用对应工具说明和必要 Skill；不固定假设某个 CUA 服务名称或 API 签名。宿主已提供可用桌面工具时可直接使用。
- **受阻时**：AX 能覆盖的工作继续执行；确需视觉/指针操作的部分在缺少会话工具或实际权限时记录阻塞并请求必要协助，不能虚构操作成功。

原 bootstrap.py 按原样保留其可选分析引擎参数；本工作流使用上述检查/Computer Use 准备，不把原生逆向分析引擎作为 B 改造的必需条件。它的历史状态目录和覆盖变量也保持原样，详见源码；安装记录不属于本次 B 的业务数据。

## AX 的实际动作

先按 B 的真实 PID 和 Bundle ID 采集；ELEMENT_PATH/TO_PATH 从最新快照或语义查询取得，不固定旧索引。原工具支持：

```bash
"$PROJECT_DIR/.harness/bin/ax" dump "$BUNDLE_ID" --pid "$PID" \
  --max-depth 80 --max-nodes 10000 --out "$PROJECT_DIR/evidence/current.ax.json"
"$PROJECT_DIR/.harness/bin/ax" perform "$BUNDLE_ID" "$ELEMENT_PATH" --pid "$PID" --action AXPress
"$PROJECT_DIR/.harness/bin/ax" set "$BUNDLE_ID" "$ELEMENT_PATH" "$VALUE" --pid "$PID" --attribute AXValue
"$PROJECT_DIR/.harness/bin/ax" key "$BUNDLE_ID" "cmd+s" --pid "$PID"
"$PROJECT_DIR/.harness/bin/ax" type "$BUNDLE_ID" "$TEXT" --pid "$PID"
"$PROJECT_DIR/.harness/bin/ax" click "$BUNDLE_ID" "$ELEMENT_PATH" --pid "$PID"
"$PROJECT_DIR/.harness/bin/ax" hover "$BUNDLE_ID" "$ELEMENT_PATH" --pid "$PID"
"$PROJECT_DIR/.harness/bin/ax" drag "$BUNDLE_ID" "$ELEMENT_PATH" "$TO_PATH" --pid "$PID"
```

原工具另支持右键、连点、修饰键和窗口相对点位，具体以工具用法为准。AXPress 直接调用可访问动作；click 根据当前 AX frame 点击；两者按实际效果选择。AXSetValue 后需要正常提交/失焦的控件，继续执行相应事件并核查结果。

## CUA 操作与动作前后取证

沿用原 Skill 的原则：AX 未覆盖控件走 Computer Use，自绘 Electron 界面后台 AX 点击无响应时切换 Computer Use，并在动作前后对照窗口截图确认状态变化。

1. 核对 B 的 PID、隔离数据和当前窗口，串行操作桌面；开始前简短提醒用户，然后直接继续。
2. 动作前采集 B 的 AX 和窗口截图，记录操作目标、前置状态及预期可观察结果。
3. 使用当前宿主已加载的 CUA 工具操作实际可见目标；按宿主工具要求取得最新界面状态、定位、点击/拖动/输入。
4. 动作后重新采集同一 B 的 AX 与截图，核实窗口、内容、状态变化；保存实际操作日志。需要测 U1 时另记录动作开始与真实完成时间。

直接使用原 ax.swift 的前后采集能力：

```bash
"$PROJECT_DIR/.harness/bin/ax" dump "$BUNDLE_ID" --pid "$PID" --skip-apple-menu \
  --out "$PROJECT_DIR/evidence/before/ax.json" --capture-dir "$PROJECT_DIR/evidence/before"
# 在此执行实际的宿主 CUA 操作
"$PROJECT_DIR/.harness/bin/ax" dump "$BUNDLE_ID" --pid "$PID" --skip-apple-menu \
  --out "$PROJECT_DIR/evidence/after/ax.json" --capture-dir "$PROJECT_DIR/evidence/after"
```

这复用原 exploration_capture.py 的“前快照 → 真实动作 → 后快照”取证方法。旧脚本本身绑定原 A 的探索项目状态，本 Skill 直接调用其已有原生采集组件，不创建旧 A 项目。探索 JPEG 不能改扩展名冒充正式 U2 PNG；正式 UI 检查点用原 testkit 的无损窗口采集函数。

## 从调查操作形成可执行测试

CUA 可用于调查和改造后的真实交互验证。正式生成的 pytest 必须包含可执行的动作与断言：复用 AXHelper、原生 AX、verifier_helpers 的鼠标/键盘/截图能力；视觉坐标操作按当前窗口和已定位目标计算并验证，不依赖一次人工操作或聊天记录才能完成。

若某条流程只能由活动宿主 CUA 操作，还没有可在独立 pytest 中运行的操作实现，就保留为待完善项；不能因调查时点成功过一次就标记自动回放通过。最终仍在 B 上执行、采集真实 Gold，纳入测试通过后交付。
