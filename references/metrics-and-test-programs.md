# 我们的指标与测试程序

本页集中说明测试目标与程序形态。实际生产流程直接复制 [原 Benchmark Gold reference](benchmark-gold.md)；指标口径、用例格式、F2 依赖、数据读取边界与 testkit 沿用原 `replicate-macos-app`，详细格式见直接复用的 [Gold 用例格式与指标细则](benchmark-gold-spec.md) 和 [D4 指标说明](d4-metric.md)。

本 Skill 生成的测试程序用于后续对复刻软件 C 的测试；改造 B、生成程序和 Gold 并在 B 上真实回放后，交付[统一测试入口](benchmark-gold.md#生成软件-c-的统一测试入口)。

## 八项指标

| 指标 | 原 Skill 的评测口径 | 在 B 上应获得的真实证据 |
| --- | --- | --- |
| F1 单项功能 | 单项用户可见功能及具体业务结果 | 正常操作路径、结果值或业务状态；按钮被点击本身不足以通过 |
| F2 连续工作流 | 由至少 2 个不同 F1 构成、在同一实例内连续执行的完整工作流 | 后一步消费前一步创建的实体/状态，最终结果与中间关系正确 |
| D1 持久化与恢复 | 保存、重开与适用异常恢复后的真实持久化业务数据 | 独立读取已保存内容、正常关闭重开及实际支持的恢复证据 |
| D3 数据完整性与关系 | 唯一性、引用完整性、级联、取消/失败原子性与无关数据不变性 | 通过公开接口读取真实实体、字段和关系，并检验 B 实际支持的规则 |
| D4 外部数据传输正确性 | 外部数据传输前后的内容正确性 | 分格式、分方向独立测试，按 [D4 规则](d4-metric.md) 提取正文、统一 NFC 与换行后比较语义 |
| S1 界面语义结构 | 原生 AX 的 semantic_v2 语义结构 | 实际 AX 快照、命名交互组件、角色组、状态与列表等语义断言 |
| U1 交互反馈 | 动作后的状态转换与响应时间 | 动作前后快照、完成条件、实测耗时及固定反馈预算 |
| U2 截图相似度 | 无损窗口截图的 SSIM / LPIPS / PSNR | 固定内容、尺寸、缩放和环境下的真实 PNG 与实际使用的指标 |

不是每条用例都同时计算八项：F1/F2/D1/D3/D4 是五套独立业务/数据用例；S1/U1/U2 只通过独立 UI 套件的检查点采集；F1～D4 禁止调用 capture_ui_checkpoint。原 Skill 的六态、隔离执行、全局语义去重及 F1→F2 失效规则继续使用。

默认业务数量沿用 250/80/150/150/40，独立 UI 套件默认 10 条，共 680 条；10 条 UI 用例共同覆盖 S1/U1/U2。业务安全下限为 10/5/10/10/5，UI 为 3；调整数量须提供具体 minimums_reason，并按原规则提供 minimums_per_metric_reasons。业务与 UI 的 minimums 冻结锁相互独立。不能用改样本名、重复断言或新增无关功能凑数；不适用的指标如实说明。当前格式没有零项不适用槽，完整包限制见 [Gold 流程](benchmark-gold.md)。

## 测试程序具体是什么

交付物是**可执行 pytest 源码、前置样例/生成代码、公开接口帮助代码、用例定义、统一测试入口、Gold 及 B 上的验证证据**。不是只有自然语言操作说明，也不是只记录鼠标坐标的宏。

```text
inputs/                         # 编写者维护的源码与定义
  F1.json                       # id、goal、preconditions、steps、checks、test
  F1/tests/test_body.py
  UI.json
  UI/tests/test_view.py
  shared/support.py
  fixtures/
benchmark_gold/                 # 原 Skill 工具生成、验证并封存
  manifest.json
  metrics/F1.json
  suites/F1/tests/test_body.py
  suites/F1/support.py
  metrics/UI.json
  suites/UI/tests/test_view.py
  validation/F1.json
  validation/UI.json
  data-interfaces.json
  evidence/F1/<case_id>/
  evidence/UI_suite/<case_id>/    # 与 evidence/ui/ 分离，适配 APFS
  ui_checks.json
  evidence/ui/<check_id>/
```

一条业务用例对应一个未参数化 pytest 节点和一个指标。程序在隔离目录准备数据，通过正常 UI/公开功能执行目标操作，读取结果做明确断言；独立 UI 用例负责采集 UI，最后清理本次实例。F2 的多个步骤写在同一用例内，保持同一个实例，不通过串行调用互相独立的 pytest 用例拼接。

下面展示典型形态，使用原 Skill 的 fixtures/帮助工具和已有测试项目的公开接口调用模式。示例中的控件名称、命令和业务方法仅适用于提供该契约的 B，生成真实套件时按调查结果填写并在 B 上执行。

## F1 与独立 UI 示例

下面沿用原 Skill 的测试形态：业务节点断言具体结果，UI 节点确定性准备状态、执行一步目标交互并采集检查点。名称和操作须按 B 的公开契约填写。

```python
import time
from benchmark_harness.testkit import wait_until
from benchmark_harness.testkit import verifier_helpers as input_tools

# suites/F1/tests/test_body.py：业务用例不采集 UI 检查点。
def test_edit_body(launch_app, ax, fresh_work_dir):
    launch_app(work_dir=fresh_work_dir)
    bodies = ax.wait_for(role="text_area", name="正文", timeout=10)
    assert len(bodies) == 1, "没有唯一可编辑正文"
    body = bodies[0]
    assert ax.action(body.id, "AXPress") or ax.click_element_cg(body.id)
    expected = "公开契约测试 Ω"
    input_tools.type_text(expected)
    ax.wait_for(role="text_area", name="正文", value=expected, timeout=8)

# suites/UI/tests/test_view.py：在独立隔离实例中采集 S1/U1/U2。
def test_ui_body_feedback(launch_app, ax, dump_ax_snapshot, fresh_work_dir,
                          capture_ui_checkpoint):
    pid = launch_app(work_dir=fresh_work_dir)
    bodies = ax.wait_for(role="text_area", name="正文", timeout=10)
    assert len(bodies) == 1
    body = bodies[0]
    assert ax.action(body.id, "AXPress") or ax.click_element_cg(body.id)
    before_ax = dump_ax_snapshot(pid)
    started = time.monotonic()
    input_tools.type_text("反馈测试 Café")
    wait_until(
        lambda: any(n.value == "反馈测试 Café"
                    for n in ax.find(role="text_area", name="正文")),
        timeout=8, interval=0.25, desc="正文反馈完成",
    )
    response_ms = (time.monotonic() - started) * 1000
    image = fresh_work_dir / "body.png"
    assert input_tools.capture_window_screenshot(pid, str(image))
    capture_ui_checkpoint(
        "UI_BODY_FEEDBACK", ax_snapshot=dump_ax_snapshot(pid), before_ax=before_ax,
        screenshots=[str(image)], response_ms=response_ms, window_ms=8000,
    )
```

`ax.find/wait_for` 返回元素列表，小写角色来自原 ROLE_MAP；元素 `.id` 是本次快照可用的定位信息，动作后重新寻找。使用 `ax.wait_for` 或 `wait_until` 做轮询断言，不在轮询外单次查询后断言。U1 使用动作前后真实证据与实测时延，禁止硬编码 `state_changed=True`；静态 S1/U2 检查点不启用 U1。这些例子验证编辑与反馈，不能替代持久化验证。

## 数据接口示例：D1 的独立读盘部分

沿用已有 Zotero/文献匣测试的形态：`Client.call` 每次从当前 `app_path` 的 Info.plist 发现可执行文件，以 `--data-dir PATH --command JSON` 启动独立进程，解析 `{ok,result}`。以下直接复用该项目的 note 保存/读取逻辑；它不是所有办公软件必须采用的命令协议。

```python
from support import Client

def test_note_html_restart(app_path, fresh_work_dir):
    client = Client(app_path, fresh_work_dir / "library")
    parent = client.create()
    original = '<h2>标题</h2><p><b>重点</b> &amp; Ω</p>'
    note = client.call('item.create', {
        'itemType': 'note', 'title': '阅读笔记',
        'parentKey': parent['key'], 'note': original,
    })
    updated = original + '<p>第二轮修改</p>'
    client.call('note.save', {'key': note['key'], 'note': updated})
    restored = client.call('item.get', {'key': note['key']})
    assert restored['note'] == updated
    assert restored['parentKey'] == parent['key']
    assert restored['title'] == '阅读笔记'
```

`support.py` 连同测试一起封装，按 B 的公开契约调用运行时 `app_path` 指向的被测应用；接口读取路径已核实为真实持久化数据。独立进程本身不保证读盘，该片段只展示读盘断言，不能作为 GUI 应用的完整重启恢复用例。D1 必须覆盖真实 GUI 写入 → 退出并重开 → 核验存储与重启后的界面；GUI 应用至少 1 条且总数 >=4 时至少 25% 为此类 GUI 用例，特殊限制按原规则提供具体 gui_coverage_reason。没有该业务实体的软件按其真实文档/工作表/幻灯片模型生成用例。

## 什么才算在 B 上通过

F2 在真实 GUI 实例连续运行；F1 超过半数为 CLI/无头时须有具体 gui_coverage_reason。D3 覆盖 GUI 取消/失败原子性、跨实体级联删除与引用完整性、唯一性冲突及无关记录不变性，不以参数报错凑数。完整要求直接沿用 [原 Skill 的细则](benchmark-gold-spec.md)。

原工具 `benchmark_gold.py validate PROJECT --metric M` 对每例真实执行：pytest 通过、退出码 0、没有执行/清理错误、业务断言有意义，且 UI 套件所需采集成功（仅 --metric UI 开启自动采证），才记录 validated。`harness.py replay PROJECT` 可汇总回放这些已验证用例，目标自动取锁定 B。

S1 自动提取会跳过部分布局容器和被动文字，额外正文、分区、对象关系须另写语义断言；不能声称默认 S1 已全部覆盖。静态截图不启用 U1；U2 缺少 LPIPS 时按原规则标注实际降级。业务通过和 UI 三项结果分开说明，不能互相替代。

全部纳入用例在 B 上通过、Gold/证据与锁定版本一致，交付测试包与 B 回放记录。后续按需进行 [C 评测与报告](evaluation.md)。冻结、导出仅是可选封装。
