# 软件 AX 与接口完善 Skill

对现成开源 macOS 软件 **B** 做可测性改造：调查实际能力，完善 AX 与公开数据接口，验证并锁版，然后生成 F1/F2/D1/D3/D4 与 S1/U1/U2 的测试和 Gold，供后续复刻软件 **C** 接受评测。无需原版软件 A。

入口是 [SKILL.md](SKILL.md)。适用原生、Electron、WebView 和自绘界面；数据可以存储在数据库、文档文件或文档包中。

## 安装与调用

```bash
git clone https://github.com/hao2530993905-eng/AX-skill.git \
  ~/.codex/skills/software-ax-interface
```

向支持本地 Skill 的 Codex 提供 B 的源码目录、构建方法、应用路径和工作目录，例如：

> 使用 $software-ax-interface 调查并改造这个软件的 AX 与公开数据接口，保留其实际业务行为，完成验证后在 B 上生成并验证八项指标的测试与 Gold。源码在……，应用在……，测试工作目录在……。

只调查、只改造或继续现有 Gold 工作时，也可明确指定阶段。Skill 会按需要加载参考文档。

## 包含内容

- 可测性调查、AX 改造、持久化接口、回归验证和 B → C 契约交付流程。
- `ax_audit.py`：分析已有 AX 快照中的定位与观测风险，保留采集范围边界。
- `readiness.py`：校验契约与验证证据，绑定源码、构建和文件摘要；锁版过期时拒绝生产正式 Gold。
- `benchmark_gold.py`：直接以 B 为依据生产、验证、冻结、导出 Gold，无旧 A/B 对齐门禁。
- `harness.py` 与内嵌 `benchmark_harness`：隔离 pytest 回放、AX/键鼠辅助程序、S1/U1/U2 评分及 HTML 报告。评测 C 必须显式提供 `--candidate`。

## 环境与验证

文档和 JSON/AX 审计可离线使用；真实应用测试需要 macOS、图形登录会话、Xcode Command Line Tools，以及实际所需的辅助功能、事件注入和屏幕录制权限。

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[blackbox,dev]'
.venv/bin/python -m pytest -q
```

LPIPS 是可选依赖，完整三指标 U2 可安装 `.[visual]`；缺失时报告须说明实际使用指标。D4 根据文件类型增加真实解析器，不能把导出成功提示当作内容正确性。

自检验证的是本 Skill 的工具与门槛，不代表 WordCraft、GridCraft 或 DeckCraft 已经完成改造。目标软件的实际测试、Gold 和证据在调用本 Skill 的具体项目中生成。

## 来源与许可

基于 MIT 许可的 `replicate-macos-app` 派生。保留其 `benchmark_harness` 0.2.0 运行组件及原始版权，来源文件摘要见 [UPSTREAM.json](UPSTREAM.json)，许可见 [LICENSE](LICENSE)。本项目新增面向现成 B 的工作流、契约检查、AX 审计、锁版门槛和 Gold 入口；无需原 Skill 安装目录。兼容字段 `original_a` 为空，不构成 A 的依赖。

旧格式要求五套业务指标最低数量为正整数，默认 100/40/40/40/40；可用带理由的自定义数量。无适用能力的指标必须如实说明并交付部分包，不得以填充用例凑成完整结果。
