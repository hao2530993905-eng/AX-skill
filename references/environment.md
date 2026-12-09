# 环境、隔离与桌面执行

基线平台为 macOS，真实 GUI 测试需要登录且未锁定的桌面。运行器自带 Swift AX/输入/进程/环境辅助源码；需要 Xcode Command Line Tools。文档与 JSON 工具不需要这些 GUI 权限。

AX、Computer Use/CUA、原生窗口截图和插件准备直接沿用原 Skill，实际入口、会话检查和前后取证见 [AX/CUA 工具](ax-cua-tools.md)。`scripts/bootstrap.py` 按原样内嵌；`--check` 离线只读检查，`--install` 按需准备 Computer Use 插件。插件安装状态与当前会话可用状态分别核实。

```bash
python3 -m venv /absolute/path/to/environment
/absolute/path/to/environment/bin/pip install -e "${SKILL_DIR}[blackbox]"
python3 "$SKILL_DIR/scripts/harness.py" doctor --cache "$PROJECT_DIR/.harness/bin"
```

选择同一个解释器执行后续命令。`doctor` 只读检查依赖、桌面、辅助功能、输入事件和屏幕录制等状态，并编译辅助程序；不会代替用户授予实际系统权限。缺少必要权限时具体说明受阻动作及系统返回，不无限重试。LPIPS 为可选依赖；需要时安装 `.[visual]`，并核实实际可用性。

开始实际桌面操作前简短告知用户并继续，不以提醒为由等待确认。测试不得改动日常文档、默认配置或真实数据。优先使用 B 已有数据目录参数；没有时完善可公开交付的隔离入口，或使用项目支持的独立文档工作流。记录隔离覆盖的偏好、自动恢复、缓存和共享状态，不能只隔离一个文件就声称全部隔离。

GUI 测试串行执行。使用已启动实例的 PID 操作和清理，不按应用名批量退出、不删除用户 Library 中的真实状态。保留失败诊断，清理本次产生的临时实例和目录。工具锁防止本 Skill 内并发，不能防止外部程序或用户修改 B；正式命令会再次检查版本摘要。

原生 AX dump 示例（先由 `doctor` 编译）：

```bash
"$PROJECT_DIR/.harness/bin/ax" dump "$BUNDLE_ID" --pid "$PID" \
  --max-depth 80 --max-nodes 10000
```

选项以实际 `--help` 为准。巨大或虚拟化界面使用限定根节点/可导航区域分别采集，记录覆盖边界；截断快照不能代表全量内容。
