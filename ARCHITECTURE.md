# 架构说明（集大成者版本）

本版本 = **自研内核** + **ima.copilot 版的两个优点**。

## 一、为什么是「集大成者」

| 能力 | 自研内核（本仓库前身） | ima.copilot 版 | 本版本 |
|---|---|---|---|
| PDF 真清洗（删原文重绘） | ✅ | ❌（覆盖层遮罩） | ✅ |
| `.doc/.wps` 不依赖 Office | ✅（纯二进制 OLE2） | ❌（需本机 Word/WPS COM） | ✅ |
| 双策略可配（假名/遮罩/按类型） | ✅ | ❌（写死按类型） | ✅ |
| 执法证号尾 2 位不保留 | ✅（锁死 `(0,0)`） | ⚠️（易被判成手机号保留后4位） | ✅ |
| 免 Python / 打包成 .bat | ✅（PyInstaller + 双 bat） | ❌（需 pip 装 ~10 包） | ✅ |
| GUI 拖放文件/文件夹 | ✅（PySide6） | ❌（tkinter 按钮选择） | ✅ |
| **thulac 模型 NER（可选）** | ❌ | ✅（默认 thulac） | ✅（可选增强，零下载词典仍默认） |
| **浏览器拖放网页界面** | ❌ | ✅（需 Flask/Gradio） | ✅（标准库 http.server，零额外依赖） |
| **自带样本 + 测试套件** | ⚠️（仅 selftest） | ✅ | ✅（tests/run.py + selftest.py） |

吸收 ima 版长处的原则：**只加它的「形态/能力」，不引入它的「短板」**——
网页界面用标准库实现而非 Flask，thulac 作为可选增强而非默认依赖。

## 二、目录结构

```
desensitizer/
├── main.py                统一入口：gui / redact / restore / types / web
├── redact/
│   ├── config.py          配置（策略、实体开关、PDF 选项、执法证号 MASK_KEEP 锁死）
│   ├── textnorm.py        FoldedText：空白折叠 + 下标映射（张  伟 / 分组身份证容错核心）
│   ├── rules.py           正则规则 + 人名扫描 + 停用词屏蔽
│   ├── engine.py          RedactionEngine：候选→仲裁→生成替换串；PseudonymGenerator
│   ├── ner.py             NER 工厂：DictionaryNER / OnnxBertNER / ThulacNER（可选）
│   ├── mapping.py         加密映射表（AES-256-GCM），redact/restore 双向
│   ├── pipeline.py        批处理、命名规则、输出目录、镜像子目录
│   ├── cli.py             argparse 子命令（含 web）
│   ├── gui.py             PySide6 桌面界面（拖放）
│   ├── webgui.py          标准库 http.server 网页界面（拖放、本机路径、zip 下载）
│   └── formats/
│       ├── docx_handler.py   docx 正文/表格/文本框/页眉页脚/脚注 + docProps 清理
│       ├── ole_handler.py    .doc/.wps 二进制 UTF-16LE 等长替换
│       ├── pdf_handler.py    PDF 三模式：clean（真清洗）/ raster / overlay
│       ├── xlsx_handler.py   XML 直改，保留图表
│       ├── ocr.py / image_handler.py  扫描件/图片 OCR 词级涂黑
│       └── txt_handler.py    纯文本
├── tests/
│   ├── _mkdocx.py         零依赖构造最小 .docx
│   └── run.py             断言式测试（核心引擎 / docx 端到端 / 网页纯函数 / thulac 回退）
├── selftest.py            原有 63 项自检
├── build.bat / redact.spec     PyInstaller 单文件 exe
├── 脱敏工具_GUI.bat / 脱敏工具_CLI.bat
└── pack_src.py            生成不含依赖的最小源码包
```

## 三、数据流

```
输入(文件/文件夹)
   │  pipeline.plan  → 拆成 (源文件, 输出文件, 输出根)
   ▼
每个输出根 = 一个 MappingStore（同一案件全卷假名一致）
   │
   ├─ 文本抽取（按格式）
   │     docx/wps/doc/xlsx/txt → 取文本块
   │     pdf  → pdfium 取字符级坐标
   │     图片/扫描件 → OCR 取词 + 坐标
   ▼
FoldedText(原文)  →  规则 + NER 产出 Candidate
   │  engine.arbitrate（按分数/长度/位置贪心去重叠）
   ▼
Span（含替换串，按原空白模式重建等长）
   │  写入映射表（加密），逐格式回写
   ▼
输出文件 <名>_脱敏.<ext> + 脱敏映射表.map + 脱敏报告.txt
```

## 四、关键技术点

1. **空白折叠（textnorm.FoldedText）**：`张  伟`、`5113 7619 6203 0329 02` 这类写法，
   折叠成哨兵串跑正则，命中后再按原排版重建替换串——一处实现，全局容错。
2. **人名扫描（rules._scan_persons）**：逐位置而非 `finditer`，避免吞并后续候选；
   配姓氏表 + 禁用字 + 公文术语 + 书名号保护过滤误报。
3. **仲裁（engine.arbitrate）**：分数降序 → 长度降序 → 位置升序，
   身份证/执法证号等强类型自然压过手机号，保证执法证号不被当手机号保留后 4 位。
4. **PDF clean 模式**：删 `Tj/TJ/'/"`
   绘制指令 → reportlab 嵌入系统中文字体按原坐标重绘 → 自动复核残留并报警。
5. **网页界面零依赖**：`http.server` + 手写 multipart 解析，拖放/本机路径双模式，结果 zip 下载。
6. **低置信度复核（吸收基石 jishi 仲裁器分桶）**：`engine.find` 中 score < `low_conf_threshold`（默认 0.8）的「软识别」命中（词典 NER 0.65~0.75、人名/机构规则形态 0.58~0.62）进入 `engine.review`，由 `pipeline.render` 在报告单列「⚠ 低置信度命中（建议人工复核）」；规则强命中（身份证/USCC 1.0，手机/执法证号 0.85~0.96）不混入。

## 五、已知边界（与两个前身一致）

- 识别率不可能 100%，导出前必须人工复核报告里的「需人工复核项」。
- `.doc/.wps` 二进制等长替换，奇数字节偏移处会漏，务必抽查。
- 网页界面处理的是**传到本机的临时副本**，结果 zip 下载后即删；本机路径模式直接落盘到源路径旁。
- thulac 未安装时 `--ner thulac` 自动回退词典识别，不中断。
