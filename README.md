# 走马楼 Zoumalou

中文文档**批量脱敏工具**（英文名 Zoumalou），面向案卷、合同、公文的去标识化处理。支持 **CLI / 桌面 GUI / 浏览器网页** 三种入口，默认**完全离线**，不依赖 Word / WPS / LibreOffice 等外部软件。

## 关于名字

**走马楼，本是「案卷」的名字。** 1996 年长沙走马楼出土十余万枚三国孙吴简牍——迄今规模最大的古代文书档案群，户籍、契约、司法文书俱全，堪称最早的案卷。本工具从事案卷与公文的去标识化，取「文书治理，一脉相承」之意。

走马楼亦为江南民居中环天井而建、可骑马回环而行的楼层，取「四通八达、遍览无余」——即全篇扫描、不留死角的检测形态。

英文名 **Zoumalou** 即音译。

## English

**Zoumalou** (走马楼 — named after the Zoumalou bamboo slips, China's largest excavated cache of ancient legal documents) is a **fully-offline batch redaction tool** for Chinese legal documents. It de-identifies case files, contracts and official documents across **31 formats** (DOCX, PDF, XLSX, PPTX, images, OFD, EML, SQLite, ...), replacing sensitive spans with **reversible pseudonyms** backed by an encrypted mapping table. Detection combines rules, dictionaries and jieba-based NER — **no cloud calls, no external office suites required**. Ships as CLI, desktop GUI and a local web UI.

核心特点：

- **真脱敏**：清除原文并重排，而非只叠遮罩层；
- **三层识别**：规则 + 词典 + jieba 分词 NER（MIT，纯本地），可关闭。识别档位：词典层零依赖；jieba 可选（MIT，随依赖安装）；另存 ner_onnx.py ONNX 重路径（需额外依赖、模型经 HF_ENDPOINT 下载，**默认不启用**——默认档零网络，ONNX 档仅在显式配置且完成下载后可用）；
- **跨文件一致**：同一批内同原文同假名；批次间默认随机，防止一张映射表被长期反推（可在高级选项关闭，退回确定性）；
- **可逆还原**：假名模式凭加密映射表还原原文，供内部核对；
- **闭环审计**：原文残留扫描（需生成映射表；默认口径不生成，见 r93）+ 引擎重扫描，辅助检出残留——**不等于保证干净**，脱敏稿对外提供须人工复核；
- **人工复核**：低置信度命中单独列出；
- **AI 回稿回填**：把 AI 返回的含假名文本换回原文，本地内存处理。

---

## 一、快速开始

```bash
# 安装（Python 环境）
pip install -r requirements.txt
pip install -r requirements-ai.txt   # 可选：jieba 分词 NER + OCR
  # 注：OCR 模型在源码运行时首次使用会下载约 15MB（走 HF_ENDPOINT，默认 hf-mirror）；桌面发行版已内置模型，无任何下载

python main.py gui                    # 桌面界面
python main.py web                    # 网页界面（浏览器 127.0.0.1:8723）
python main.py redact -i "D:\案卷\2026张三案"    # 命令行
```

无 Python 的机器：在构建机上跑一次 `build.bat`，把生成的 `dist\走马楼\` 整个文件夹拷过去即可，目标机免环境、免联网。

产出目录版结构：

```
dist\走马楼\
├─ 走马楼.exe              薄启动器
├─ app\redact\               业务源码（更新补丁只覆盖这里）
├─ _internal\                第三方依赖 + OCR 模型 + VC++ 运行库
└─ 走马楼_GUI.bat / 走马楼_CLI.bat
```

> 目录模式启动快、可增量更新；单文件模式会把几百 MB 模型压进一个 exe，启动慢且无法增量更新。

---

## 二、能力一览

| 维度 | 支持情况 |
|---|---|
| 格式 | 31 种：`.doc` `.docx` `.wps` `.pdf` `.pptx` `.xlsx/.xlsm` `.txt/.md/.csv`、图片（jpg/jpeg/png/bmp/gif/tif/tiff/webp）、`.ofd`、`.rtf`、`.html/.htm`、`.eml`、`.msg`（Outlook 邮件，产物重建为标准 `.eml`）、`.svg`、`.xml`、`.odt/.ods/.odp`、`.db/.sqlite/.sqlite3`（SQLite 数据库） |
| 扫描件 / 图片 | OCR 后词级像素涂黑，含倾斜校正 / 对比度增强 / 去噪（按质量门控触发） |
| 中文 NER | 词典层（零依赖）+ jieba 分词（MIT）；附小型繁体高频繁体词表，`臺北市`、`買賣契約` 等不切碎。**这是分词词表，非繁体 NER 模型**，繁体案卷仍建议人工复核 |
| 印章提示 | 可选检测疑似红色印章区域，按圆度给「高/中疑似」分级。**只提示、不自动涂黑**，默认关 |
| 脱敏策略 | `pseudonym` 假名 / `mask` 等长遮罩 / `per_type` 按类型指定 |
| 跨文件一致性 | 同批次内完全一致；批次间默认随机（可关） |
| 可逆还原 | 假名模式凭加密映射表还原；遮罩 / 光栅不可逆 |
| 脱敏后审计 | `audit` 命令 / GUI 审计页：原文残留扫描 + 引擎重扫描 |
| 假名复原自检 | `pseudonym-check` 命令：验证假名派生含随机盐、不可从替换值反推（只读） |
| 假名冲突检测 | `conflict-check` 命令：不同原文共用假名 / 同人被拆多假名（只读） |
| 集合风险告知 | `mosaic-risk` 命令：按材料集合评估马赛克效应再识别风险（只读） |
| 边缘证件类型 | 驾驶证号 / 纳税人识别号 / 医保社保卡号 / 职业资格证号 / MAC 地址 / 车架号 / IMEI / 军官证 / 组织机构代码 / 工商注册号 / 回乡证 / 海关编号 / 医疗机构登记号（13 类，默认关，语境词守卫防误报） |
| 元素级安全标签 | JSON 报告含 `processing_labels`（PSEUDED/MASKED/REDACTED），支撑审计举证 |
| 映射表保管期限 | `retention` 子命令：设置期限/检查状态/到期安全销毁（默认不启用） |
| 隐形溯源水印 | `watermark` 子命令：按接收者用零宽字符嵌入/提取/移除；批量脱敏开启水印后按格式自动注入（文本零宽字符、docx/xlsx/pptx 元数据、PDF 元数据）（默认不启用） |
| 结构化数据脱敏 | CSV 按列头语义识别实体类型逐单元格脱敏；SQLite 遍历所有表按列头脱敏后写入新库（不修改原库） |
| k-匿名风险审计 | 批量完成后读映射表统计各实体类型独立实体数，少于 k（默认 5）的类型标注重识别风险 |
| 重识别风险评估 | 多维度综合评估：k-匿名 + 假名唯一性 + 批次规模风险，输出高/中/低风险等级 |
| 合规报告 | 批量报告附 PIPL 第 51 条 / 等保 2.0 / GDPR Recital 26 合规矩阵，标注各标准满足情况 |
| 动态脱敏预览 | GUI 选中单个文件时内存脱敏预览（不落盘），确认后导出；后台线程执行不冻结界面 |
| 假名可读性 | 地址 / 机构 / 案号的假名用虚构地名取代通篇「某」，如汉东省、江城市；其后层级以「某」补位 |
| 人工复核 | 低置信度命中单独列出；复核台可逐项裁决、采纳 AI 建议 |
| 大批量 | 文件数或体积超阈值自动分片为短生命周期子进程 |
| 依赖 | 核心功能零外部办公软件；AI 组件缺失自动降级词典层 |

### 脱敏对象（实体类型）

全部 42 类实体（`CUSTOM` 强制脱敏词除外，它由词库驱动）均可在 GUI
「实体类型」面板统一勾选配置，无需手改 config.json。默认启用 17 类：

> **两系分治**：行政执法系与司法监察系的姓名分开处理。`OFFICER_NAME`
> （执法人员姓名）默认脱敏；`JUDICIAL_NAME`（司法监察人员姓名）默认关闭，
> 公开裁判文书等场景可保留审判、检察等人员姓名，按需勾选才脱敏。

`PERSON` 人名 · `OFFICER_NAME` 执法人员姓名 · `OFFICER_ID` 执法证号 ·
`ID_CARD` 身份证号 · `PHONE` 电话/手机 · `ADDRESS` 地址 · `ORG` 单位/机构 ·
`USCC` 统一社会信用代码 · `BANK_CARD` 银行卡号 · `CASE_NO` 案号 ·
`PLATE` 车牌 · `EMAIL` 邮箱 · `URL` 网址 · `IP_ADDR` IP 地址 · `PASSPORT` 护照/通行证号 ·
`DOC_NO` 文书/证据编号 · `SOCIAL` 微信/QQ/社交账号

默认关闭 18 类（按需勾选，或 CLI 用 `--entities all`）：

`ACCOUNT` 银行账号 · `DATE` 日期 · `AMOUNT` 金额 · `PROPERTY_CERT` 权属证书编号 ·
`COORD` 经纬度坐标 · `DRIVER_LICENSE` 驾驶证号 · `TAX_ID` 纳税人识别号 ·
`MEDICAL_ID` 医保/社保卡号 · `PROFESSIONAL_ID` 职业资格证号 · `MAC` MAC 地址 ·
`VIN` 车架号 · `IMEI` 设备识别码 · `MILITARY_ID` 军官证号 · `ORG_CODE` 组织机构代码 ·
`BUSINESS_REG` 工商注册号 · `HOME_PERMIT` 回乡证号 · `CUSTOMS_NO` 海关编号 ·
`MED_INST` 医疗机构登记号 · `SECURITY_CODE` 证券代码 · `PRODUCT` 产品名 ·
`REG_NO` 登记证号 · `RECORD_NO` 备案号 · `LICENSE_NO` 许可证号 ·
`JUDICIAL_NAME` 司法监察人员姓名

> 日期、金额、权属证书、坐标默认**关闭**（脱掉会让脱敏稿失去案情可用性）；
> 证件类边缘实体同理，需要时再开。

### 两个刻意的设计

- **带空格人名**：`张  伟`、`李 明`、`库尔班·买买提` 归一到同一假名，替换后保留原空格排版；数字间空格同理。
- **执法证号尾部不留**：整串全遮、尾 2 位一律不保留（强制锁死，命令行不可覆盖）。

### 残余风险告知（重要）

本产品属于**假名化**（可逆假名 + 加密映射表），不是匿名化。脱敏产物仍保留案情、
时间线、地点组合、机构层级等上下文信息——在「LLM + 全网搜索」的时代，这些上下文
存在被交叉推理重识别的残余风险（2026 年多项研究实证：AI 辅助去匿名化可达 67% 召回 /
90% 精度，成本仅数美元）。请注意：

- 映射表（`.map`）是还原唯一凭据，须与脱敏产物**分开保管**（本产品已做密码派生 +
  密钥分离，但持有映射表者对数据负完整保护义务）；
- 对重识别风险敏感的场景（公开公示、外部共享），建议缩短产物留存时间、限制交叉使用，
  或改用「删改式脱敏 + 人工复核」；
- 产品的审计证明与映射表留痕（r828/r833）即为合规审计链，请妥善归档。

---

## 三、使用入口

### 3.1 桌面 GUI

双击 `走马楼_GUI.bat`，或把文件/文件夹**拖到 bat 上**。有「脱敏 / 还原 / 审计 / 复核 / 关于」五个标签页，支持拖放添加、策略与类型勾选、OCR/NER 开关、进度显示、按映射表还原。高级开关集中在「高级选项…」对话框。

> 「实体类型」面板默认折叠，展开后**全部 42 类实体一举可勾选**
> （含驾驶证号、纳税人识别号、MAC 地址等边缘证件类型），面板内自适应滚动、不撑视口；折叠时标题显示「已启用 N/42」。

### 3.2 命令行

```bash
python main.py redact -i "D:\案卷\2026张三案" --strategy pseudonym --pdf-mode clean
python main.py audit  -i "D:\案卷\2026张三案_脱敏"
python main.py types            # 全部实体类型
python main.py materials        # 材料类型模板
```

常用参数：

| 参数 | 说明 |
|---|---|
| `-i / --input` | 文件或文件夹，可重复指定 |
| `-s / --strategy` | `pseudonym`（默认）/ `mask` / `per_type` |
| `--entities` | 逗号分隔类型名，或 `all` |
| `--mask-char` | 遮罩字符，默认 `＊` |
| `--pdf-mode` | `clean`（默认）/ `raster` / `overlay` |
| `--pdf-dpi` | 光栅化分辨率，默认 200 |
| `--ner` | `auto` / `dict` / `jieba` / `off` |
| `--no-pseudonym-randomize` | 关闭批次间随机化，退回确定性假名 |
| `--no-ocr` | 关闭 OCR：扫描页与独立图片不再识别，文档内嵌照片原样保留（产物禁止外发） |
| `--skip-images` / `--skip-pdf` / `--skip-ofd` | 跳过独立图片 / PDF / OFD 文件（不生成脱敏稿）。**命令行默认三类都跳过**，需用 `--process-images` / `--process-pdf` / `--process-ofd` 显式纳入；图形界面则相反，PDF 与 OFD 始终处理，只有扫描件与图片由界面上的「处理扫描件」开关控制 |
| `--officers` | 执法人员姓名，逗号分隔，任何位置强制脱敏 |
| `--whitelist` / `--blacklist` / `--blacklist-file` | 豁免词 / 强制脱敏词 / 词库文件 |
| `-p / --password` | 映射表密码（写映射表时必填，至少 8 位且含字母和数字） |
| `--reuse-mapping` | 载入历史映射表继续脱敏并写回，跨批次假值一致（须配 `-p`，案卷分批时用） |
| `--low-conf` | 低置信度阈值（0~1），默认 0.8 |

> **词库**：识别器漏掉的词（本案专有的企业简称、项目代号）写进**强制脱敏词库**——命中一律脱敏、优先于白名单；要保留的词（机关全称）写**豁免词库**。均为本地纯文本（每行一词、`#` 注释），GUI 有对应按钮，命令行用 `--blacklist / --whitelist`。留空即不启用。

### 3.3 网页界面

```bash
python main.py web                  # 自动打开浏览器
python main.py web --port 9000 --no-browser
```

拖放文件到浏览器脱敏并下载 zip，或填「本机路径」让工具在本地直接生成 `_脱敏` 目录。另有还原、审计、复核等标签页。仅本机监听，零额外依赖、零联网。

---

## 四、核心工作流

### 脱敏 → 审计 → 还原

1. **脱敏**：按上面任一入口执行，产出 `_脱敏` 目录 + `脱敏映射表.map`（如开启）+ `脱敏报告.txt`。
2. **审计**：`python main.py audit -i "<脱敏输出根>"`——退出码 0 表示**已启用的检查项无命中**（默认不生成映射表时原文串残留扫描不可用，不等于绝对无泄漏）。GUI 用第三个标签页。
3. **还原**（仅假名模式、内部核对）：
   `python main.py restore -i "<脱敏文件或目录>" -m "脱敏映射表.map" -p <密码>`
   PDF 仅 `clean`+`pseudonym` 可还原；mask/raster/图片/扫描件不可逆。

> 映射表是还原的唯一凭据，加密后丢密码无法恢复。**还原产物即原文，绝不可当脱敏稿外发。**

### AI 回稿回填

行业通行的 `脱敏 → AI 处理 → 回填` 三明治流程：把脱敏稿交给 AI，再把 AI 返回文本里的假名换回原文。

- GUI「还原」页 →「AI 回稿回填…」对话框；网页高级折叠区同名入口；API `POST /api/ai-restore`。
- 选一张映射表、填密码、粘贴 AI 回稿，点回填即可。全程本地内存：**不写盘、不联网、不改动映射表**。
- **必须用产生该批假名的同一张映射表**（假名批次间随机）；结果须人工复核。

---

## 五、详细参考

### 输出规则

| 输入 | 输出位置 | 文件名 |
|---|---|---|
| 文件夹 | 源文件夹父目录下 `<源文件夹名>_脱敏/`（镜像子目录树，每级都加 `_脱敏`） | `原名_脱敏.扩展名` |
| 单个文件 | 与源文件同目录 | `原名_脱敏.扩展名` |

重复运行自动排除输出目录与上一轮产物，不会自我嵌套或二次脱敏。

**文件名默认同样脱敏**（ 中的「原名」经假名映射，人名/机构案卷名不会出现在输出文件名里； 可关）。

### PDF 三种模式

| 模式 | 底层原文 | 产物特点 |
|---|---|---|
| **`clean`（默认）** | 已彻底删除 | 保留矢量与版式，可检索可复制 |
| `raster` | 已彻底删除 | 整页图像化涂黑，不可检索、体积大 |
| `overlay` | **仍在** | 只叠白块，仅视觉脱敏（不推荐用于敏感分发） |

`clean` 处理完会自动复核文本层，若仍检出原文片段会在报告中报警、提示改用 `raster`。已知边界：嵌在表单域等特殊结构里的文字可能覆盖不到，由复核机制报出。

### 配置文件

可用 `config.json` 固化配置（缺省用内置默认值）：

```json
{
  "strategy": "pseudonym",
  "per_type_strategy": { "OFFICER_ID": "mask", "PERSON": "pseudonym" },
  "enabled": ["PERSON", "OFFICER_ID", "ID_CARD", "PHONE", "ADDRESS", "ORG", "USCC", "BANK_CARD", "CASE_NO", "PLATE", "EMAIL"],
  "mask_char": "＊",
  "use_ner": "auto",
  "use_ocr": true,
  "pdf_mode": "clean",
  "pdf_rasterize_scan": true,
  "low_conf_threshold": 0.8,
  "pseudonym_randomize": true
}
```

### 大批量与可靠性

GUI 与 CLI 均内置**自动分片**：文件数或总体积超阈值即拆为短生命周期子进程，进程退出即归还内存，避免长驻进程累积卡死。两个阈值：`batch_shard_threshold`（默认 100 文件）、`batch_shard_size_mb`（默认 1024 MB），分片产物与整批产物逐字节一致。

卡死时：①按年份/案卷分批；②改用 CLI 版（输出可见）；③关掉浏览器/虚拟机释放内存；④必要时按本机实测调 `RCS_ORT_INTRA=1` / `OMP_NUM_THREADS=1`（不改变默认行为）。

安装目录 `log/` 下有 `运行心跳.txt`（零原文进度）、`卡死堆栈.log`（全线程栈）、`诊断错误.log`，卡死请一并提交。`RCS_DIAG=0` 可关闭诊断三件套。

### 机器可读报告与集成契约

`--json-report <路径>` 额外写出 JSON 报告（默认关），只含计数、状态、固定标识与文件哈希，**零原文口径**：不写实体原文、假名、映射表或低置信明细。

CLI 子命令：`gui` `web` `redact` `restore` `audit` `pseudonym-check` `conflict-check` `mosaic-risk` `identifiability-check` `retention` `watermark` `integrity` `evidence`（`bundle` 组装 / `verify` 校验证据包）`types` `materials` `presets` `stats` 等，完整参数见 `--help`。**退出码**：`0` = 至少一份成功或输入为空；`1` = 存在失败 / 参数错误 / 报告写出失败。编排请按退出码判定，不要解析中文控制台输出（Windows 控制台为 GBK）。

网页端本地 HTTP 路由：`/api/redact`、`/api/restore`、`/api/path`、`/api/integrity`、`/api/clipboard`、`/api/ai-restore`、`/api/review_map`、`/api/review_export`、`/api/review_progress_save`、`/api/review_progress_restore`、`/api/download`。全部仅本机可达、零遥测。

### 场景预设

工具默认按**执法案卷流转 / 对外提供**口径：案号、执法人员姓名与执法证号默认脱敏，默认不生成映射表。这是既定口径，不回退。

最高人民法院审判管理办公室 2026-01-08 就「上网裁判文书公开」答记者问：当事人姓名、法人及其他组织名称隐名，而审判人员、法官助理、书记员姓名及案号不隐名。当事人隐名规则出自现行《关于人民法院在互联网公布裁判文书的规定》第九条。两者是**用途差异**，不是对错关系。

显式可选预设：`python main.py redact -i <路径> --preset public_doc`（上网文书公开：不脱敏审判人员姓名与案号，当事人保留姓氏＋某、不可还原，报告附口径说明）。**工具仅提供技术配置，不作合规认定**。

---

## 六、已知限制

1. 识别率不可能是 100%，导出前必须人工复核报告里的低置信度命中与需人工复核项。
2. `.doc` / `.wps` 二进制等长替换只在文本区生效，奇数字节偏移处可能漏，务必抽查。
3. PDF 扫描页依赖 OCR，手写体与低清扫描件识别率明显下降。
4. 繁体 / 英文案卷的 NER 支持有限（分词词表不等于繁体 NER 模型），建议人工复核。
5. 映射表是还原唯一凭据，丢密码无法恢复；本工具刻意走分层识别，导出前务必人工复核。

## 七、合规提示

- 脱敏稿对外提供须按本单位保密与案件管理制度执行。
- **用途差异**：执法案卷流转/对外提供（默认口径）与上网裁判文书公开是两种场景——后者按最高人民法院 2026-01-08 口径不隐名审判人员姓名与案号（当事人保留姓氏＋某）。详见上文「脱敏策略」与 `--preset public_doc`；两种用途没有谁更合规，按实际用途选择。
- 还原仅供内部核对，还原产物即原文，**切勿直接外发**。
- 本工具不收集、不上传任何案卷内容，默认全程离线。

更多架构细节见 [ARCHITECTURE.md](ARCHITECTURE.md)。
