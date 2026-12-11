# 验证、锁版与契约交付

## 改造回归

按原始 B 行为记录，验证已有功能、主要流程、取消/错误处理、保存和重开；新 AX 内容、名称与状态随操作真实更新。接口与 UI 必须操作同一隔离文档或数据目录。

数据接口修缮验收须同时核对读取正确性与完整性、实际数据范围的覆盖验证，以及接口目录和实现的一致性。已确认缺陷未修复或覆盖尚未验证完整时，不能宣布数据接口修缮完成。正式测试回放通过不能替代这项验收。

至少验证：

- 从公开语义定位目标，实际触发操作，再读取明确业务结果。
- UI 保存的数据经独立公开读盘入口读到；关闭重开后仍一致。
- 对未保存编辑、失败、取消和 B 实际支持的恢复流程分别核实。
- 数据接口暴露字段与真实文件一致；关系、顺序、类型和资源引用按适用范围核对。
- 改造前已有业务行为保持正确；业务缺陷修复或行为变化单列记录。
- U1 从真实动作开始到预先约定完成条件，采集时延或明确状态变化。

截图和 AX 证据均从当前应用采集。测试工具的合成 fixture 只能验证工具自身，不得拿来作为 B 验收证据。

## 锁版工具的能力边界

```bash
python3 "$SKILL_DIR/scripts/readiness.py" init "$PROJECT_DIR" \
  --source "$SOURCE_DIR" --source-path Sources --source-path Package.swift --reference "$APP_B"
python3 "$SKILL_DIR/scripts/readiness.py" inspect "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" check "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" lock "$PROJECT_DIR"
python3 "$SKILL_DIR/scripts/readiness.py" status "$PROJECT_DIR"
```

源码输入按真实项目调整，包含业务源码、资源、依赖锁文件和构建配置。默认跳过 `.git/node_modules/.venv/__pycache__/.build/build/dist/.ax-skill/benchmark_gold`，不应把唯一业务源码放在被忽略构建目录。构建所用本地依赖也须登记可追溯版本。源码符号链接须位于登记源码根目录内。

`inspect` 给出当前构建、源码和四份契约/范围文件摘要。验证记录绑定这份身份，证据文件另外记录摘要。`check` 校验声明与 AX 快照、动作/状态、关系目标、证据摘要及能力覆盖；`lock` 保存当前通过结果。工具不会执行验证记录中的命令，也无法证明一份伪造日志来自真实应用，执行模型负责真实运行和审阅内容。

锁定后每次 Gold 写命令重新核对当前文件。不能手工修改锁来接受变化。若变化：重新真实验证，更新记录，重新 lock，使用 `benchmark_gold.py reset-reference PROJECT --reason ...` 归档旧状态，再重跑所有受绑定变化影响的正式验证。冻结版本修订须用新 version，保留历史。

`replica/` 只是继承运行器的工作/历史目录命名；本项目不创建旧 `replica/app.json`，不接入 A/B 对齐门槛。

## 随软件和测试交付的内容

提供锁定 B 的源码、构建方法和应用身份；实际业务范围；AX 契约（稳定名称、角色、分区、动作及状态读取）；公开数据接口清单、字段与关系语义、错误和保存读取边界；所需文件/传输格式说明。README 与 data-interfaces.json 须和实际实现一致。

正式测试的依赖文件必须打入套件 files，不能依赖开发机的私有工作目录。固定预期来自锁定 B，字段与关系口径预先写入 Gold，不能在每次运行时根据实际返回自动缩小断言。公开契约与测试依赖的版本须一致。

交付报告分别列明改造通过项、各指标在 B 上的真实回放结果、S1 评分覆盖和额外语义断言、U1 场景、U2 实际依赖、未覆盖或阻塞项。完整八项未完成时明确保留缺口。软件修缮验收与所有纳入测试回放均通过并交付后，本 Skill 的工作结束。
