# C 的回放评测与报告

使用已冻结 Gold 和实现 B 公开契约的候选 C。无需运行 B 或原版 A；B 的固定预期已经在包中。运行环境需安装此 Skill 的自包含工具与所需测试/解析依赖。

```bash
python3 "$SKILL_DIR/scripts/harness.py" doctor --cache "$PROJECT_DIR/.harness/bin"
python3 "$SKILL_DIR/scripts/harness.py" gold-check --gold "$GOLD_DIR"
python3 "$SKILL_DIR/scripts/harness.py" test --gold "$GOLD_DIR" \
  --candidate "$APP_C" --output "$RUNS_DIR" --cache "$PROJECT_DIR/.harness/bin"
```

本 Skill 的 harness 入口要求显式 `--candidate`，避免省略后误评 B。自检 B 时也显式传 B 路径；它属于 B 回放自检，不宣称已经验证真实 C。`--metric M`、`--case ID` 可缩小范围，正式指标仍需 frozen；`--allow-validated` 只用于预冻结诊断，`--inspect-draft` 不赋予正式资格。

每个用例在独立 pytest 子进程和工作目录执行，GUI 部分保持串行。F2 内部保留同一实例与连续状态。`APP_PATH` 和 fixture `app_path` 指向候选；数据接口必须调用候选入口并读取候选独立数据。候选接口缺失时按实际失败记录，不自动回读 B 数据。

命令输出中的 `run` 是本轮运行目录：

```bash
python3 "$SKILL_DIR/scripts/harness.py" verify "$RUN_DIR"
python3 "$SKILL_DIR/scripts/harness.py" report "$RUN_DIR"
```

verify 核验受控文件、事件链和汇总完整性；report 生成 HTML，展示五项业务指标以及 S1/U1/U2 结果与 B/C 证据。保留未执行、跳过、阻塞、环境失效和清理错误，不能折算成通过。

`--tests DIR` 可提供适配当前候选交互的公开操作实现（`DIR/M/tests/...`，节点名与用例一致），运行器记录实际测试摘要。适配不得更改 Gold 的业务目标、预期、反馈预算或评分来迁就 C；同一公开契约应优先使用同一测试脚本。

最后交付运行命令、候选身份、Gold 身份、范围、结果目录、HTML 与完整性校验结果。明确 UI 分数与业务断言的独立性，以及 S1 默认未覆盖的额外契约、U2 依赖和未支持能力。
