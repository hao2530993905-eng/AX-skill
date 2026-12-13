# 软件 C 评测

在测试包根目录使用 Python 3.11+、macOS 和 Xcode Command Line Tools。按用例安装 D4 解析器及应用专用依赖。完整 U2 可加装 `.[visual]`。

```bash
python3 -m pip install '.[blackbox]'
python3 scripts/harness.py doctor
python3 run_tests.py --candidate "/Applications/C.app"
```

评测 C 时显式传入 `--candidate`。省略时评测引擎会尝试回退到 Gold 记录的 B。全量正式评测使用已冻结的 Gold。部分包用 `--metric` 或 `--case` 选择已有指标或用例。对已验证尚未冻结的指标追加 `--allow-validated` 进行预评测。

```bash
python3 run_tests.py --candidate "/Applications/C.app" --metric F1 --metric D1
python3 run_tests.py --candidate "/Applications/C.app" --metric UI --allow-validated
python3 scripts/harness.py blackbox plan --gold benchmark_gold --inspect-draft
```

`run_tests.py` 调用 `scripts/harness.py test`，默认将运行记录、`harness_run.json` 与 `report.html` 写入 `results/` 下的新运行目录。使用 `python3 scripts/harness.py verify "$RUN_DIR"` 复核本次记录。
