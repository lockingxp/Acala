# 执法案卷脱敏工具

农业 / 行政执法案卷（立案审批表、询问笔录、现场检查笔录、处罚决定书、合同、合作社资料等）的**批量脱敏工具**。
支持 **CLI / 桌面 GUI / 浏览器网页** 三种入口，默认**完全离线可用**，不依赖 LibreOffice、Word、WPS 等外部软件。

> 自研内核（PDF 真清洗、纯二进制 `.doc/.wps` 处理、加密映射表、双策略、执法证号尾位锁死），并吸收多款开源脱敏工具被反复验证的有效做法（校验位合法假名、三层识别、跨文件一致、加密映射、人工复核），含 thulac / ONNX BERT 双模型 NER（可选增强）与浏览器拖放网页界面。
> 详见文末「吸收的开源方案」与 [ARCHITECTURE.md](ARCHITECTURE.md)。

---

## 一、能力一览

| 维度 | 支持情况 |
|---|---|
| 输入输出格式 | `.doc` `.wps` `.docx` `.pdf` `.xlsx/.xlsm` `.txt/.md/.csv` `jpg/jpeg/png/bmp/tif/tiff/webp` |
| 扫描件 / 图片 | OCR 识别后词级像素涂黑；OCR 引擎为可选组件，含倾斜校正 / 对比度增强 / 去噪（按质量门控触发） |
| 中文 NER | **三种后端全部内置、离线可用**：词典层（零依赖）+ **thulac**（清华分词标注）+ **ONNX BERT**（CLUENER2020），`auto` 模式自动融合 |
| 脱敏策略 | **假名替换（pseudonym）/ 等长遮罩（mask）/ 按类型分别指定（per_type）**，可配 |
| 跨文件一致性 | **同一文件夹（同一案件）内假名完全一致**，由映射表保障 |
| 脱敏后审计 | `audit` 子命令 / GUI 审计标签页：原文残留扫描（真泄漏 / 白名单）+ 引擎重扫描 |
| 覆盖面 | docx 正文、表格、文本框、页眉页脚、脚注、批注；`.doc` 走二进制等长替换；xlsx 走 XML 直改；**OFD 版式文档（GB/T 33190-2016）原地等长替换，版式与坐标不变** |
| 可逆还原 | 假名模式下可按加密映射表**还原回原文**（用于内部核对）；遮罩/光栅模式不可逆 |
| 人工复核 | 低置信度（软识别）命中在报告中**单独列出**，提示重点核对 |
| 依赖 | 核心功能不依赖任何外部办公软件；AI 组件缺失时自动降级到词典层 |

### 脱敏对象（实体类型）

`PERSON` 人名 · `OFFICER_NAME` 执法人员姓名 · `OFFICER_ID` 执法证号 ·
`ID_CARD` 身份证号 · `PHONE` 电话/手机 · `ADDRESS` 地址 · `ORG` 单位/机构/合作社 ·
`USCC` 统一社会信用代码 · `BANK_CARD` 银行卡号 · `CASE_NO` 案号 ·
`PLATE` 车牌 · `EMAIL` 邮箱 · `ACCOUNT` 银行账号 · `DATE` 日期 · `AMOUNT` 金额 ·
`PROPERTY_CERT` 权属证书编号 · `COORD` 经纬度坐标

> 日期、金额、权属证书、坐标默认**关闭**——把它们也脱掉会让脱敏稿失去案情可用性，需要时加 `--entities all` 或在 GUI/Web 的类型开关区勾选开启。

### 两个刻意的设计

- **中间带空格的人名**：`张  伟`、`李 明`、`库尔班·买买提` 都能识别，且三种写法归一化到**同一个假名**，替换后保留原空格排版。数字间空格同理（`5113 7619 6203 0329 02` 与 `511376196203032902` 同一假名）。
- **执法证号尾部不留**：形如 `15060519088`，脱敏后整串全遮，尾部 2 位一律不保留（配置里强制锁为 `(0, 0)`，命令行无法覆盖），避免被误判成手机号而保留后 4 位。

---

## 二、安装

### 方案 A：免 Python / 免 pip（推荐给最终使用人）

在一台**已装 Python** 的机器上跑一次 `build.bat`，产出目录版 `dist\执法案卷脱敏工具\`
（内含 exe、全部依赖、三个 NER 模型）。把**整个文件夹**拷到目标机器即可，
目标机**不需要任何环境、不需要联网下载任何模型**。

```
dist\执法案卷脱敏工具\
├─ 执法案卷脱敏工具.exe      薄启动器
├─ app\redact\*.py          业务源码（更新补丁覆盖这里）
├─ models\cluener_onnx\     ONNX BERT NER 模型（397MB）
├─ _internal\               第三方依赖 + thulac 模型（486MB）+ VC++ 运行库
└─ 脱敏工具_GUI.bat / 脱敏工具_CLI.bat
```

> **为什么是目录而不是单个 exe**：单文件模式会把几百 MB 的模型全部压进一个 exe，
> 启动慢、无法增量更新；目录模式启动快，且**业务源码独立放在 `app\` 目录**，
> 后续更新只需覆盖该目录（见「更新与补丁」），无需重打 1.3GB 的全量包。

### 方案 B：已有 Python 的环境

```bash
pip install -r requirements.txt      # 核心依赖
pip install -r requirements-ai.txt   # 可选：中文 NER（ONNX/thulac）+ OCR
python main.py gui                   # 启动桌面 GUI
```

全程离线可用；AI 组件缺失时自动降级到词典层，不阻断主流程。

### 运行测试

```bash
python tests/run.py        # 零依赖断言测试：核心引擎 / docx 端到端 / PDF 还原 / 低置信度复核 / 网页纯函数 / thulac 回退
python selftest.py         # 原有 63 项自检（PDF 真清洗、doc 二进制、跨文件一致等）
```

---

## 三、三种使用入口

| 入口 | 启动方式 | 适用场景 |
|---|---|---|
| 桌面 GUI | 双击 `脱敏工具_GUI.bat` 或 `python main.py gui` | 日常批量、可视化、拖放 |
| 命令行 | `脱敏工具_CLI.bat redact -i ...` 或 `python main.py redact -i ...` | 脚本化、定时任务、服务器 |
| 网页 | `python main.py web`（浏览器访问 `http://127.0.0.1:8723/`） | 临时拖放、无界面服务器、内网共享 |

### 3.1 桌面 GUI

双击 `脱敏工具_GUI.bat`，或直接把**文件/文件夹拖到 bat 上**。
支持拖放添加、策略选择、实体类型勾选（全类型复选框）、OCR/NER 开关、跳过图片/PDF 开关、进度与逐页 PDF 进度、按映射表还原，以及**审计标签页**（脱敏后自查，见「七、脱敏后审计」）。

### 3.2 命令行

```bash
脱敏工具_CLI.bat redact -i "D:\案卷\2026张三案"
# 或
python main.py redact -i "D:\案卷\2026张三案" --strategy pseudonym --pdf-mode clean
```

常用参数：

| 参数 | 说明 |
|---|---|
| `-i / --input` | 文件或文件夹，可重复指定 |
| `-s / --strategy` | `pseudonym`（假名，默认）/ `mask`（等长遮罩）/ `per_type` |
| `--entities` | 逗号分隔的类型名，或 `all` |
| `--mask-char` | 遮罩字符，默认 `＊`（全角星号） |
| `--pdf-mode` | `clean`（真清洗，默认）/ `raster` / `overlay` |
| `--pdf-dpi` | 光栅化分辨率，默认 200 |
| `--ner` | `auto` / `dict` / `onnx` / `thulac` / `off` |
| `--no-ocr` | 关闭 OCR |
| `--officers` | 执法人员姓名，逗号分隔，任何位置强制脱敏 |
| `--whitelist` | 白名单词，逗号分隔（命中即不脱敏） |
| `-p / --password` | 映射表加密密码 |
| `--low-conf` | 低置信度阈值（0~1），低于此值的命中在报告中单列待复核，默认 0.8 |
| `--skip-images` | 跳过所有图片文件（不脱敏、记备注）。默认**处理** |
| `--skip-pdf` | 跳过所有 PDF 文件（不脱敏、记备注）。默认**处理** |
| `--skip-ofd` | 跳过所有 OFD 版式文档（不脱敏、记备注）。默认**处理** |

> **默认处理范围**：图片、PDF、OFD 三类文件**默认全部参与脱敏**。
> 图形界面里对应三个勾选项「处理图片文件 / 处理 PDF 文件 / 处理 OFD 文件」，
> **默认全勾选**；取消勾选即跳过该类文件。命令行用 `--skip-images` /
> `--skip-pdf` / `--skip-ofd` 显式跳过。

脱敏后自查（审计）：

```bash
python main.py audit -i "D:\案卷\2026张三案_脱敏"     # 扫描输出目录的原文残留 + 引擎重扫描
```

查看全部类型与帮助：`python main.py types`、`python main.py --help`。

### 3.3 网页界面（浏览器拖放，零额外依赖）

```bash
python main.py web                  # 自动打开浏览器，访问 http://127.0.0.1:8723/
python main.py web --port 9000 --no-browser
```

- **脱敏标签页**：直接把文件/文件夹**拖进浏览器**脱敏并下载结果 zip；也可填「本机路径」让工具在本地直接生成 `_脱敏` 目录（与 CLI/GUI 行为一致）。
- **还原标签页**：上传脱敏稿 + 映射表 JSON/map + 密码，下载 `_还原` 结果 zip（仅假名模式可还原）。
- 底层仅用标准库 `http.server` + 手写 multipart 解析，**不引入 Flask / Gradio** 等额外依赖；上传文件先做路径穿越防护。

---

## 四、输出规则

| 输入 | 输出位置 | 文件名 |
|---|---|---|
| 文件夹 | **源文件夹的父目录**下 `<源文件夹名>_脱敏/`（子目录结构镜像） | `原名_脱敏.扩展名` |
| 单个文件 | 与源文件同一目录 | `原名_脱敏.扩展名` |

同时产出：
- `脱敏映射表.map` —— 加密映射表（可还原，**保管好密码**）；
- `脱敏报告.txt` —— 统计、原文→替换值节选、**低置信度命中（待人工复核）**、合规提醒。

重复运行时自动排除输出目录，不会自我嵌套；源目录里残留的上一轮产物（`_脱敏` 目录、报告、映射表）也会被自动跳过，不会被当成原文二次脱敏。

---

## 五、PDF 三种模式（重要区别）

这是本工具与「覆盖层遮罩」类方案最关键的差别，请按需选择：

| 模式 | 做法 | 底层原文 | 产物特点 |
|---|---|---|---|
| **`clean`（默认）** | 删除原内容流的文本绘制指令（`Tj/TJ/'/"`），再按原字符坐标重绘脱敏后文本 | **已彻底删除** | 保留矢量图形与版式，可检索可复制 |
| `raster` | 整页渲染成位图后涂黑 | 已彻底删除 | 图像化，不可检索，体积大 |
| `overlay` | 只叠加不透明白块 | **仍在** | 保留一切，仅视觉脱敏（不推荐用于敏感分发） |

`clean` 模式处理完会**自动复核**：重新抽取输出文本层，若仍检出原文片段，会在报告里点名报警，提示改用 `raster`。

> `clean` 的已知边界：文字若嵌在 Form XObject 或表单域里，删除指令这一步覆盖不到。这类残留由上面的复核机制报出来，不会静默放过。

---

## 六、还原（可逆脱敏）工作流

假名（`pseudonym`）模式下，脱敏稿**不含任何明文**，只有映射表持有者能还原。用途是**内部核对**（确认某份脱敏稿对应哪份原件）——还原产物就是原文，**绝不可当脱敏稿外发**。

- **CLI**：`python main.py restore -i "<脱敏文件或文件夹>" -m "脱敏映射表.map" -p <密码>`
- **网页**：还原标签页上传脱敏稿 + 映射表 + 密码 → 下载 `<名>_还原.<ext>` 的 zip。
- **PDF 还原**：仅 `clean` + `pseudonym` 模式可还原（删除文本后按坐标重绘原文）；`mask`/`raster` 模式底层已无明文，不可逆。
- **docx / xlsx / txt**：按映射表反向替换文本层，还原原文。
- `doc` / 图片 / 扫描件：遮罩或像素级涂黑，不可逆，请保留原始文件用于核对。

---

## 七、脱敏后审计

脱敏完成后建议跑一次**审计**（`audit`），闭环确认「脱敏稿真的干净」：

1. **原文残留扫描**：载入 `脱敏映射表.map`，逐明文查所有 `*_脱敏` 输出文件。命中分两类——**白名单**（按设计保留，如法院名称中的「烟台市蓬莱区」）与**真泄漏**（原文敏感串原样出现，必须修复）。
2. **引擎重扫描**：对脱敏稿重新跑纯规则引擎；先把假名 token 化成 `PN_<type>_<i>` 不可视记号，排除「假名被引擎重新识别」的模拟误报，剩下的命中即漏网实体。

- **CLI**：`python main.py audit -i "<脱敏输出根目录>"`，退出码 0 表示无真泄漏、无重扫描遗漏。
- **GUI**：第三个标签页「审计」，选输出目录后一键运行。
- 典型结果（真实 16 文件案卷）：`真泄漏: 0, 白名单: 2, 引擎重扫描遗漏: 0, 已扫描输出文件数: 14`。

---

## 八、低置信度命中与人工复核

> 借鉴调研报告中「识别率非 100%，必须人工复核」的反复强调，以及基石 jishi 的**仲裁器分桶**思路：
> 把确定的「强识别」与不确定的「软识别」**断开**，不确定的单独列出供人工重点核对。

- 规则类命中通常置信度 ≥ 0.85（身份证/统一社会信用代码通过校验位为 1.0，手机/执法证号 0.85~0.96）；
- 词典 NER 命中 0.65~0.75，模型 NER（ONNX/thulac）0.80~0.90；人名/机构/地址的规则形态识别约 0.58~0.62；
- **置信度低于 `low_conf_threshold`（默认 0.8）的命中**，在 `脱敏报告.txt` 中单列于「⚠ 低置信度命中（建议人工复核）」章节，标注原文→替换值、置信度、来源（规则/NER）。

这样，身份证、电话等硬命中不会干扰视线，而人名、地址等易误报的软命中会被点亮提醒人工核对。阈值可在 config 或 `--low-conf` 调整。此外，上下文增强会把紧邻类型标签词的候选提分（如人名旁「姓名：」+0.25），让有标签配合的命中移出复核桶，净化复核列表。

---

## 九、配置文件

可用 `config.json` 固化常用配置（缺省则用内置默认值）：

```json
{
  "strategy": "pseudonym",
  "per_type_strategy": { "OFFICER_ID": "mask", "PERSON": "pseudonym" },
  "enabled": ["PERSON", "OFFICER_ID", "ID_CARD", "PHONE", "ADDRESS", "ORG", "USCC", "BANK_CARD", "CASE_NO", "PLATE", "EMAIL"],
  "mask_char": "＊",
  "recursive": true,
  "use_ner": "auto",
  "use_ocr": true,
  "skip_images": false,
  "skip_pdf": false,
  "clean_metadata": true,
  "pdf_mode": "clean",
  "pdf_dpi": 200,
  "pdf_rasterize_scan": true,
  "officer_names": [],
  "whitelist": [],
  "low_conf_threshold": 0.8
}
```

---

## 十、吸收的开源方案

调研报告覆盖了 legal-doc-redactor、基石 jishi、doc-anonymizer 等 9 款工具及 14 个补充候选。本工具吸收的可验证有效做法：

| 来源 | 吸收点 |
|---|---|
| 基石 jishi | 校验位合法假名（身份证/USCC/银行卡号生成后仍过校验位）、**仲裁器分桶→低置信度人工复核**、跨文件一致假名、AES 加密映射表 |
| legal-doc-redactor | 零依赖 HTML/文本脱敏范式、按类型可配的正则族 |
| doc-anonymizer | GUI + NER 双通道识别思路 |
| ima.copilot 版 | **thulac 模型 NER（可选增强）**、**浏览器拖放网页界面**（本工具用标准库实现，不引入 Flask） |

与 `ima.copilot` 版的关键差异（已逐行对比 `agri_redact_v2_20261031.zip`）：

| 能力 | ima.copilot 版 | 本工具 |
|---|---|---|
| PDF 脱敏本质 | 覆盖层遮罩（`add_redact_annot`+`insert_text`），**底层原文仍在** | `clean` 模式**删除原文绘制指令**，真清洗 |
| PDF 还原 | `batch.py` 导入路径错误（`from .readers.pdf_restore import …` 而文件在顶层），**调用即 ImportError** | 还原功能可用，clean+假名模式端到端验证通过 |
| 依赖 | 需 pip 装约 10 个包（含 Flask） | 核心零额外依赖，网页用标准库 |
| 测试 | 有样本意识但**未覆盖还原路径**，漏掉导入 bug | `tests/run.py` + `selftest.py` 共 100+ 断言，含 PDF 还原/低置信度复核 |

---

## 十一、测试

```bash
python tests/run.py        # 179 项断言：核心引擎 / docx 端到端 / PDF 真清洗+还原 / 审计闭环 /
                           #   低置信度复核 / OCR 容错与纠错 / 网页 / GUI·Web 类型开关
python selftest.py         # 63 项原有自检：PDF 真清洗、doc 二进制、跨文件一致等
```

---

## 十二、已知限制

1. **识别率不可能是 100%**（同类商业工具官方口径也只有 80%~90%）。导出前必须人工复核报告里的「低置信度命中」与「需人工复核项」。
2. `.doc` / `.wps` 是二进制等长替换，只在 UTF-16LE 文本区生效，且只能在偶数字节偏移处对齐命中；奇偏移会漏，务必抽查。
3. PDF 扫描页依赖 OCR，手写体与低清扫描件识别率明显下降。
4. 页眉页脚按确认口径不作脱敏要求。
5. 映射表是还原的唯一凭据，加密后丢密码无法恢复，请本机妥善保管。

---

## 十三、合规提示

- 脱敏稿件对外提供，须按本单位保密与案件管理制度执行。
- 还原功能仅供内部核对；还原产物即为原文，**切勿直接外发**。
- 依赖全部采用 BSD / LGPL / Apache-2.0 许可，刻意避开了 AGPL 的 PyMuPDF。
- 本工具不收集、不上传任何案卷内容；默认全程离线运行。

---

## 十四、目录结构

```
desensitizer/
├── main.py                统一入口：gui / redact / restore / types / web
├── redact/
│   ├── config.py          配置（策略、实体开关、PDF 选项、low_conf_threshold、执法证号 MASK_KEEP 锁死）
│   ├── textnorm.py        FoldedText：空白折叠 + 下标映射（张  伟 / 分组身份证容错核心）
│   ├── rules.py           正则规则 + 人名扫描 + 校验位过滤 + 停用词屏蔽
│   ├── engine.py          RedactionEngine：候选→仲裁→生成替换串；PseudonymGenerator；低置信度复核收集
│   ├── ner.py             NER 工厂：DictionaryNER / OnnxBertNER / ThulacNER（可选）
│   ├── mapping.py         加密映射表（AES-256-GCM），redact/restore 双向
│   ├── audit.py           脱敏后审计：原文残留扫描（真泄漏/白名单）+ 假名 token 化引擎重扫描
│   ├── pipeline.py        批处理、命名规则、输出目录、镜像子目录、还原管线、报告渲染、逐页进度
│   ├── cli.py             argparse 子命令（redact / restore / audit / types / web）
│   ├── gui.py             PySide6 桌面界面（拖放、类型开关、审计标签页）
│   ├── webgui.py          标准库 http.server 网页界面（脱敏/还原双标签、本机路径、zip 下载）
│   └── formats/
│       ├── docx_handler.py   docx 正文/表格/文本框/页眉页脚/脚注 + docProps 清理
│       ├── ole_handler.py    .doc/.wps 二进制 UTF-16LE 等长替换（可选 COM 转换）
│       ├── pdf_handler.py    PDF 三模式：clean（真清洗）/ raster / overlay；含可逆还原
│       ├── xlsx_handler.py   XML 直改，保留图表
│       ├── ocr.py / image_handler.py  扫描件/图片 OCR 词级涂黑
│       └── txt_handler.py    纯文本
├── tests/                 断言式测试（核心引擎 / docx / PDF 还原 / 低置信度复核 / 网页 / thulac 回退）
├── selftest.py            原有 63 项自检
├── build.bat / redact.spec     PyInstaller 单文件 exe
├── 脱敏工具_GUI.bat / 脱敏工具_CLI.bat
└── pack_src.py            生成不含依赖的最小源码包
```

更多架构细节见 [ARCHITECTURE.md](ARCHITECTURE.md)。
