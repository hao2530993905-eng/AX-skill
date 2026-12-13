# D4 的指标说明

**D4（外部数据传输正确性）**：比较导入、导出、剪贴板、拖放等操作前后的数据内容，检查是否发生丢失、增加或错误改变（非数据传输型的外部系统交互，如 URL Handler 等，归入 `F1`）。

- **构建数据**：Gold 和测试脚本包含内容明确的测试数据及准备过程，包括生成待导入文件、创建待导出的业务数据等。所需样例文件或生成代码随 Gold 套件提供，使每条用例能够独立准备数据并执行。
- **比较内容**：导入时，将输入内容与应用实际接收的数据比较；导出时，将应用中待导出的数据与输出文件内容比较。其他传输方式同样比较发送与接收的实际内容。接收的数据没有独立文件时，通过应用的数据访问接口读取实际内容，再整理成相同的可比较表示。
- **通过条件**：使用对应文件类型的工具解析传输前后的内容，对解析结果执行规范化（至少包括 **Unicode NFC 归一化** 与规范语义整理）后再比较；涉及格式转换时，与 Gold 中经参考版 B 核实的预期语义内容比较。

比较的基本形态如下（示意）：

```python
import unicodedata

def canonical_text(text: str) -> str:
    return unicodedata.normalize("NFC", text).replace("\r\n", "\n").strip()

解析1 = 规范化(工具(传输前文件))
解析2 = 规范化(工具(传输后文件))
assert 解析1 == 解析2
```

测试脚本直接调用所选包或命令行工具，比较其读取出的内容数据；返回库对象、数组等结果时，提取可比较的内容或使用工具提供的内容比较方法。同类型文件复用相同的方法，无须为每份文件重新枚举检查项。文件的压缩方式、序列化编号等差异，按不改变内容含义的方式统一处理。

## 规范化比较、HTML 提取与用例隔离要求

为防止跨实现误报与测试短路漏检，编写或审查 D4 用例与解析辅助函数时**必须遵守以下三条硬规则**：

1. **强制 Unicode NFC 归一化与语义等价比较**：
   - macOS / Cocoa / WebKit 在文件名、剪贴板与文本导出中常混用 NFC 与 NFD 组合字符（如拉丁重音、东亚字符变体）。所有 D4 解析器与断言在执行字符串相等、字典键比对或集合比较前，**必须**统一调用 `unicodedata.normalize("NFC", text)`（并规整 `\r\n` 为 `\n`）。
   - 执行**规范语义比较**而非逐字节/实现耦合比对：聚焦核心业务内容与必填字段，忽略不影响语义等价的可选无损元数据与序列化形态差异（例如：目标实现额外保留的原始 ISSN/导出器版本注释、XML 属性顺序、BibTeX 大括号/引号转义写法、JSON 缩进或实现特定的 `<style>` CSS 样式包装）。
2. **禁止 `HTMLParser.handle_data()` 裸扫 HTML（避开 `<style>`/`<script>` 污染）**：
   - **严禁**直接使用标准库 `html.parser.HTMLParser.handle_data()` 拼接全部文本节点——`HTMLParser` 会把 `<style>` 中的 CSS 规则、`<script>` 脚本及 `<head>` 元信息一并送入 `handle_data()`，导致不同实现的 CSS 样式包装被误判为内容错误。
   - **推荐做法**：优先使用 `beautifulsoup4`（导入名 `bs4`，已纳入 `install_d4_tools.sh`）或 `lxml.html` 先移除非正文标签再提取并做 NFC 归一化：
     ```python
     import unicodedata
     from bs4 import BeautifulSoup

     def extract_html_text(html_source: str) -> str:
         soup = BeautifulSoup(html_source, "html.parser")
         for tag in soup(["style", "script", "noscript", "head"]):
             tag.decompose()
         text = " ".join(soup.get_text(separator=" ").split())
         return unicodedata.normalize("NFC", text)
     ```
   - 若仅使用标准库 `HTMLParser`，必须显式维护 `<style>`/`<script>`/`<head>` 的嵌套深度计数并在非零深度时忽略 `handle_data()`。
3. **禁止多格式/多阶段早退循环（Fail-Fast Mega-Loop）**：
   - **严禁**将多种独立格式（如 5 种 XML/文献格式）或“导出 + 导入”双向流程塞入同一条用例的 fail-fast `for` 循环中——首个格式断言失败会立即中止用例，导致其余全部格式与所有导入用例完全未执行，掩盖真实覆盖率与缺陷定位。
   - **隔离规范**：不同传输格式、不同方向（导出 vs 导入）须拆分为独立 D4 用例（推荐 **1 格式 × 1 方向 = 1 条独立用例**）；若业务上确需在单条用例内校验多项子结果或阶段，必须使用收集式断言（如 `pytest-check` 的 `check` fixture，或先收集全部子项/阶段结果与差异列表后再统一断言），确保任一项失败不会短路跳过后续项。

## 文件类型与解析工具

下表列出测试脚本可使用的工具。安装脚本准备其中的开源 Python 包与命令行工具；Python 标准库无须额外安装。

**调用路径与运行环境**：Agent 生成或执行 D4 测试前，按以下优先级定位工具清单 `tools.json`：

1. 环境变量 `D4_TOOLS_MANIFEST` 指定的路径；
2. 设置了 `AX_SKILL_STATE_DIR` 时，`$AX_SKILL_STATE_DIR/d4-tools/tools.json`；
3. Skill 目录下的 `.d4-tools.json` 中 `manifest` 字段指向的路径；
4. 默认路径 `~/.local/share/software-ax-interface/d4-tools/tools.json`（Skill 更新导致 `.d4-tools.json` 缺失时自动回退至此）。

清单中 `python` 指向预装 `[blackbox]`（安装时加 `--with-visual` 则同时包含 `[visual]`）与全部 D4 解析包的 Python 3.12 解释器，`commands` 给出命令行工具的绝对路径，`python_packages` 列出已安装的解析包，`environment_script` 指向可启用该环境的脚本。

- **在 B 上执行**：使用清单中的 python 运行 `benchmark_gold.py validate PROJECT --metric D4` 或 `harness.py replay PROJECT --metric D4`。两者复用原 Skill 的独立 pytest 子进程，继承当前解释器；无需原复刻项目的 project_runtime.py 或 runtime.json。
- **CLI 工具调用**：测试脚本调用 ffmpeg、gdalinfo、assimp、h5diff 等外部命令时，优先读取清单 commands 中的绝对路径，避免依赖当前 Shell 的 PATH。

| 文件类型 | 解析工具 |
| --- | --- |
| CSV、TSV | Python 标准库 `csv` |
| JSON | Python 标准库 `json` |
| XML、SVG | Python 标准库 `xml.etree.ElementTree`，或 `lxml` |
| HTML、XHTML、富文本导出 | `beautifulsoup4`（导入名 `bs4`）或 `lxml.html`（先剔除 `<style>`/`<script>` 再提取正文并做 NFC 归一化） |
| plist | Python 标准库 `plistlib` |
| ZIP、IDML 等文档包 | Python 标准库 `zipfile`，展开后解析内部文件和资源 |
| Sketch `.sketch` | Python 标准库 `zipfile`、`json`，读取文档与资源 |
| GraphPad `.prism` | Python 标准库 `zipfile`、`csv`、`json`，展开并读取文档包 |
| DOCX | python-docx（导入名 `docx`） |
| XLSX | openpyxl |
| PPTX | python-pptx（导入名 `pptx`） |
| PDF | pypdf |
| PNG、JPEG、TIFF 等图像 | Pillow（导入名 `PIL`） |
| EXR 等图像 | OpenImageIO |
| PSD、PSB | psd-tools（导入名 `psd_tools`） |
| WAV、AIFF、FLAC、MP3、MOV、MP4 等音视频 | FFmpeg，解码后比较音频采样或视频帧及时间信息 |
| MIDI | Mido |
| MusicXML 等乐谱 | music21，比较可使用 musicdiff |
| DXF | ezdxf |
| Rhino `.3dm` | rhino3dm / openNURBS |
| STEP、IGES、BREP | Open Cascade，通过 cadquery-ocp 调用（导入名 `OCP`） |
| IFC | IfcOpenShell / IfcDiff |
| USD、USDA、USDC、USDZ | OpenUSD，通过 `usd-core` 包的 `pxr` 模块读取 |
| OBJ、STL、glTF、FBX 等三维文件 | Assimp 的 `assimp` 命令，读取为场景数据 |
| HDF5 | `h5py`，或 h5diff |
| MAT | SciPy；v7.3 文件使用 `h5py` 读取 HDF5 内容 |
| SPSS `.sav`、Stata `.dta` | pyreadstat |
| FCPXML、AAF、EDL 等时间线文件 | OpenTimelineIO 及 `OpenTimelineIO-Plugins` |
| GeoTIFF 等地理栅格 | GDAL 的命令行工具 |

DWG 使用 ODA Drawings SDK 等支持该格式的工具；其他私有工程格式使用相应解析工具或原应用 SDK。这些 SDK、授权及原应用运行时另行准备，不属于安装脚本的自动安装范围。

## 工具无法使用时主动上报
Agent 在修缮 B 或生成、执行测试脚本时，若发现工具清单缺失、包无法导入、命令不存在、文件无法解析或工具不支持当前格式，应停止受影响用例并主动上报：工具名称、文件类型、工具清单路径、当前 Python 或命令路径、实际调用方式及原始错误信息。工具未能取得实际内容时，不得将该用例记为通过。
