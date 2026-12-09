# Gold 格式与 testkit

## Schema v2

`benchmark_gold/manifest.json` 使用 `schema_version: 2`、`format: "metric-cases"`。各指标的定义、套件、验证和证据分别放在 `metrics/M.json`、`suites/M/`、`validation/M.json`、`evidence/M/`；AX/PNG 检查点在 `evidence/ui/`，索引是 `ui_checks.json`。

manifest 记录 `reference_b` 应用身份、`.ax-skill` 产生的 `project_binding`、五指标状态、最低数量、全局规范化和 U2 配置，以及受控文件摘要。兼容字段 `original_a` 为空。不要手工修改 manifest 或调用底层 seal 接受变更。

## generate 输入

```json
{
  "gold_id": "DOCUMENT_GOLD",
  "version": "v1",
  "files": {
    "tests/test_body.py": "inputs/F1/tests/test_body.py",
    "support.py": "inputs/shared/support.py",
    "fixtures/body.json": "inputs/fixtures/body.json"
  },
  "cases": [{
    "id": "F1_EDIT_BODY",
    "goal": "输入指定正文并验证编辑结果",
    "preconditions": ["隔离空白文档"],
    "steps": ["聚焦正文", "输入约定文本并提交"],
    "checks": [{"claim": "正文内容与输入一致", "expected": "测试正文 Ω"}],
    "test": "tests/test_body.py::test_edit_body",
    "timeout": 120
  }]
}
```

`files` 的键是套件内相对目标路径，值是工作项目内相对来源路径。输入中的脚本必须已经实现真实操作和断言；这里的格式示例不附带可冒充目标验证的空测试。ID 全局唯一，字符为 `[A-Za-z0-9][A-Za-z0-9_.-]*`。一个 test 节点归属一个用例，禁止参数化套出重复计数。

首次自定义数量时，在顶层同时写入全部五个指标的 `minimums` 与 `minimums_reason`；后续沿用冻结配置。`references` 是可选资料注释，不构成候选机文件依赖。全局 semantic_key 对前置、步骤及断言做归一化去重，还须人工复核自然语言同义重复。

F2 额外设置 `continuous: true`，步骤改为至少两个不同 F1 引用：

```json
{
  "continuous": true,
  "steps": [
    {"f1_id": "F1_EDIT_BODY", "action": "输入本流程正文"},
    {"f1_id": "F1_APPLY_FORMAT", "action": "对刚输入的正文应用格式并核实保留内容"}
  ]
}
```

这是 F2 条目的附加形状，其他 id/goal/preconditions/checks/test 等字段仍必填。用例在同一实例内连续执行，引用不意味着调用其他独立 pytest 用例。修改被引用 F1 会使 F2 失效并要求重新验证。

## 公开契约和数据断言

每条正式测试从 fixture `app_path` 或 `APP_PATH` 发现当前候选；CLI 可执行文件由其 Info.plist 的 `CFBundleExecutable` 解析。所有文件和数据目录来自本用例隔离目录。将对比所需字段、关系及规范化固定在 Gold，不能在 C 上动态减少预期。

F 类 UI 用例用真实界面路径执行目标操作。D1/D3 通过公开 committed-storage 读取断言；D4 使用真实外部产物及必要接收端接口。格式解析与业务断言应能发现实际错误，不能只比较截图、数量或 `ok: true`。允许按 B 实际语义做明确的身份重映射、字段排序或数值容差，不得宽泛删除业务数据。

## testkit API

pytest 进程由运行器显式加载 `benchmark_harness.testkit.plugin` 和 `benchmark_harness.metric_plugin`。常用 fixtures：

- `app_path`、`fresh_work_dir`、`launch_app`：当前候选及独立运行目录。
- `ax`：惰性绑定最近一次 `launch_app(...)` 的 PID；也可用 `ax_for(pid)`。
- `dump_ax_snapshot(pid)` 或 `ax.dump_snapshot()`：原生 `{"roots": [...]}` 快照。
- `gold_case`：当前冻结用例定义。
- `capture_ui_checkpoint`：记录候选证据；在 B 的 validate 中自动写入参考证据。

`ax.find`/`wait_for` 使用映射后小写角色，如 `button/text_field/text_area`；返回 AXElement 对象，访问 `.id/.name/.value`。`ax.tree()` 是调试格式，不能传给评分。辅助工具模块 `testkit.verifier_helpers` 提供窗口截图、键鼠等；通过公开动作或正常事件提交，不注入 B 私有状态。

## UI 基准采集

测试在真实业务检查点调用：

```python
capture_ui_checkpoint(
    "UI_BODY_EDITED",
    ax_snapshot=dump_ax_snapshot(pid),
    before_ax=before,
    screenshots=[str(window_png)],
    response_ms=observed_ms,
    window_ms=2000,
    state_changed=actual_changed,
    capture_status="ok",
)
```

`before`、`window_png`、`observed_ms`、`actual_changed` 都由真实动作和采集得到；不能写常量 true 冒充状态变化。计时从用户动作开始到预先定义的完成条件，排除前置数据准备和最后截图成本。预算按场景设置并随 Gold 固定。

静态检查点只传当前 AX/PNG，省略响应/转换参数，此时 U1 是 not_applicable。提供响应或转换参数后默认窗口为 2000ms，也可明确指定。`capture_status != "ok"` 禁止写入正式参考。

也可显式导入离线采集：

```json
{
  "schema_version": 2,
  "format": "metric-ui-checks",
  "checks": [{
    "id": "UI_BODY_EDITED",
    "case_id": "F1_EDIT_BODY",
    "metric": "F1",
    "label": "实际编辑后的文档",
    "ax": "evidence/body.ax.json",
    "screenshots": ["evidence/body.png"]
  }]
}
```

使用 `benchmark_gold.py ui-checks PROJECT DOCUMENT [--metric M] [--replace]`，默认合并。输入文件为项目相对路径；工具归档到包内并写实际摘要。冻结检查点受保护，不得原地覆盖。

## 评分和结果边界

- S1 为 `semantic_v2`，使用 14 组公开 role_group 和语义断言，禁止 selector/attributes 中的 identifier；自动提取有局限，见 [AX 说明](ax.md)。核心正文和关系须额外业务断言。
- U1 读取实际候选的状态变化和耗时，不能把静态截图当作反馈验证。
- U2 为 SSIM 0.35、LPIPS 0.35、PSNR 0.30。无 LPIPS 时按实际实现重归一并标 `lpips_missing`，不能声称三指标全部运行。

UI 评分写入结果，不会自动令普通 pytest 业务断言失败。业务结果与三项 UI 分数分别报告；要求额外语义约束影响通过时须写明确业务断言。

业务结果保留 passed/failed/blocked/invalid/skipped/not_evaluated 六态，非 passed 不算通过。清理错误单独报告且阻止正式 Gold 验证通过。回放结果有问题时修复真实操作或断言，不修改 Gold 期望来迁就 C。
