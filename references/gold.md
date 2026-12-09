# 基于锁定 B 生成测试、Gold 与真实回放

先完成 [真实验证与锁版](verification.md)。此入口直接调用内嵌 v2 引擎，以 `.ax-skill` 锁版为门槛，不读取旧复刻项目状态，不要求 A/B AX 对齐或原软件验收。

## 用例设计与指标

| 指标 | 独立目标与必要断言 |
| --- | --- |
| F1 | 正常 UI 或公开功能的单项业务结果；点击成功不算结果正确 |
| F2 | 至少两个不同 F1 在同一实例连续执行，后一步使用前一步产物 |
| D1 | 保存、关闭、重开，以及适用恢复后的真实落盘数据 |
| D3 | B 实际支持的实体、引用、顺序、完整性、取消/失败和无关数据不变性 |
| D4 | 外部传输前后真实内容、类型、资源及关系；使用适用格式解析器 |
| S1 | 原 Skill 引擎的 AX 语义结构评分；额外分区、正文、关系断言单独说明 |
| U1 | 真实动作与预先声明的反馈完成条件，以及实际时延/状态转换 |
| U2 | 固定环境、内容、窗口、缩放下的实际无损窗口 PNG |

五套业务用例各自隔离并独立执行；不能依赖其他用例的遗留状态。每例一个未参数化 pytest 节点、一个指标归属，不能复制断言跨指标重复计数。UI 三项通过相关业务用例检查点采集，须有明确场景覆盖。

数量配置沿用引擎默认 `100/40/40/40/40`，可按 B 真实能力提供全部五个键的自定义正整数 `minimums` 与非空 `minimums_reason`。不要求为了默认数量新增业务功能或编造场景。某指标确实无适用能力时记录不适用，冻结可用单指标并交付部分目录；当前整包 export 要求五项正式状态，不能声称已导出完整包。

## 执行命令

```bash
python3 "$SKILL_DIR/scripts/benchmark_gold.py" plan "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" generate "$PROJECT_DIR" "$PROJECT_DIR/inputs/f1.json" --metric F1
python3 "$SKILL_DIR/scripts/benchmark_gold.py" validate "$PROJECT_DIR" --metric F1 --cache "$PROJECT_DIR/.harness/bin"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" check "$PROJECT_DIR"
```

按依赖分别生产和验证 F2/D1/D3/D4。`validate` 已在 B 上真实回放并采集 Gold；需要汇总报告时可继续对同一 B 回放：

```bash
python3 "$SKILL_DIR/scripts/harness.py" replay "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/harness.py" verify "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" report "$RUN_DIR"
```

`RUN_DIR` 来自本轮 replay 输出。入口从锁版信息读取 B，拒绝外部应用参数；可以用 `--metric M` 或 `--case ID` 选择范围。它直接调用原 Skill 的执行器，接受 validated/frozen 用例，无需先冻结才证明 B 上通过。

纳入用例在 B 上通过，交付测试程序、Gold 和真实证据后结束。需要封装交付时，可选执行冻结和导出；这不增加新的被测对象或阶段：

```bash
python3 "$SKILL_DIR/scripts/benchmark_gold.py" freeze "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/benchmark_gold.py" export "$PROJECT_DIR" "$PROJECT_DIR/exports/gold-v1.zip"
```

`validate` 在 B 上逐例启动真实 pytest 子进程，全部通过、退出码为零且无执行/清理错误才写入 validated。失败不保留假通过资格；正式证据仅保留最近通过记录，失败诊断留在包外工作目录。UI 参考采集随验证完成，捕获失败不能写入 Gold。

`freeze` 核验数量、当前定义摘要、验证回执、F1→F2 依赖和 B 锁版。`export` 校验正式整包，只打包受控文件；不覆盖已存在目标。工具输出实际状态；B 回放结果与可选冻结状态分别报告。

## 版本变更

套件变更通过新输入重新 generate，不能改冻结文件。冻结指标修订使用新 `version`，旧版本保留历史。F1 定义改变会使引用它的 F2 失效；自定义最低数量和 UI 全局配置在存在冻结历史时受保护。

B 源码、应用、契约或验证证据变化时：实际重验 → 更新 fingerprints/证据 → lock → 以下重绑 → 重跑正式指标：

```bash
python3 "$SKILL_DIR/scripts/benchmark_gold.py" reset-reference "$PROJECT_DIR" --reason "本次实际变更说明"
```

它归档旧状态，统一降为 draft 并清理旧验证和 UI 证据。不能仅替换应用路径，沿用旧 Gold 通过记录。
