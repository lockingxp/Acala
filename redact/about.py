"""关于信息：作者 / 版权声明 / 内嵌文档（r107）。

GUI「关于」标签页与命令行版本输出共用本模块。所有内容完全离线：
作者与版权是常量，README / 更新记录优先读本地文件，读不到时回退到
**打包时内嵌**的副本。

文档来源口径（单一信源，零手动同步）：
  * 源码模式：工程根目录的 README.md / WHATSNEW.md 就是最新内容；
  * 打包模式（exe / 目录版）：工程根已不存在，使用内嵌副本——
    _pack_patch.py 每次生成补丁前会把根目录两个文档刷新进本模块
    标记块之间的 README_DOC / WHATSNEW_DOC，补丁随之分发；
  * 完全离线：只读本地文件与内嵌文本，无任何联网调用（最高目标）。

注意：下方的 pack-docs 标记行必须顶格独占一行——_pack_patch.py 用
行首锚定正则定位它们（本 docstring 也会提到标记名，不能误命中）。
"""

from __future__ import annotations

import os
import sys
from typing import List

AUTHOR = "redact-dev"
COPYRIGHT = "© 2026 不动脱敏。内部使用，保留所有权利。"

# @pack-docs-begin@
README_DOC = r"""


# 不动脱敏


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

- **执法证号尾部不留**：形如 `1506XXXXXXXX`，脱敏后整串全遮，尾部 2 位一律不保留（配置里强制锁为 `(0, 0)`，命令行无法覆盖），避免被误判成手机号而保留后 4 位。


---


## 二、安装


### 方案 A：免 Python / 免 pip（推荐给最终使用人）


在一台**已装 Python** 的机器上跑一次 `build.bat`，产出目录版 `dist\不动脱敏\`

（内含 exe、全部依赖、三个 NER 模型）。把**整个文件夹**拷到目标机器即可，

目标机**不需要任何环境、不需要联网下载任何模型**。


```

dist\不动脱敏\

├─ 不动脱敏.exe      薄启动器

├─ app\redact\*.py          业务源码（更新补丁覆盖这里）

├─ models\cluener_onnx\     ONNX BERT NER 模型（397MB）

├─ _internal\               第三方依赖 + thulac 模型（486MB）+ VC++ 运行库

└─ 不动脱敏_GUI.bat / 不动脱敏_CLI.bat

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

| 桌面 GUI | 双击 `不动脱敏_GUI.bat` 或 `python main.py gui` | 日常批量、可视化、拖放 |

| 命令行 | `不动脱敏_CLI.bat redact -i ...` 或 `python main.py redact -i ...` | 脚本化、定时任务、服务器 |

| 网页 | `python main.py web`（浏览器访问 `http://127.0.0.1:8723/`） | 临时拖放、无界面服务器、内网共享 |


### 3.1 桌面 GUI


双击 `不动脱敏_GUI.bat`，或直接把**文件/文件夹拖到 bat 上**。

支持拖放添加、策略选择、实体类型勾选（全类型复选框）、OCR/NER 开关、跳过图片/PDF 开关、进度与逐页 PDF 进度、按映射表还原，以及**审计标签页**（脱敏后自查，见「七、脱敏后审计」）。


### 3.2 命令行


```bash

不动脱敏_CLI.bat redact -i "D:\案卷\2026张三案"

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

| `--blacklist` | 强制脱敏词库（黑名单），逗号分隔；命中一律脱敏、优先于白名单 |

| `--blacklist-file` | 强制脱敏词库文件（UTF-8，每行一个词，`#` 注释） |

| `-p / --password` | 映射表加密密码 |

| `--low-conf` | 低置信度阈值（0~1），低于此值的命中在报告中单列待复核，默认 0.8 |

| `--skip-images` | 跳过所有图片文件（不脱敏、记备注）。默认**处理** |

| `--skip-pdf` | 跳过所有 PDF 文件（不脱敏、记备注）。默认**处理** |

| `--skip-ofd` | 跳过所有 OFD 版式文档（不脱敏、记备注）。默认**处理** |


> **默认处理范围**：图片、PDF、OFD 三类文件**默认全部参与脱敏**。

> 图形界面里对应三个勾选项「处理图片文件 / 处理 PDF / 处理 OFD 文件」，

> **默认全勾选**；取消勾选即跳过该类文件。命令行用 `--skip-images` /

> `--skip-pdf` / `--skip-ofd` 显式跳过。


> **词库（黑名单 / 白名单）**：识别器漏掉的词（如本案专有的企业简称、

> 项目代号）可写进**强制脱敏词库**——命中一律脱敏、优先于白名单豁免、

> 与已识别区间重叠按已替换处理；需要保留的词（如机关全称）写**豁免词库**。

> 两个词库都是本地纯文本（每行一个词、`#` 注释），GUI 用「强制脱敏词库… /

> 豁免词库…」按钮、网页版用文本框、命令行用 `--blacklist / --whitelist`

> （或 `--blacklist-file` 文件）。词库文件默认不存在，**留空即不启用**，

> GUI 首次打开只给注释示例。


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

| 文件夹 | **源文件夹的父目录**下 `<源文件夹名>_脱敏/`（完整镜像子目录树，**每个目录与文件都加 `_脱敏`**） | `原名_脱敏.扩展名` |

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

---


## 十一、测试


```bash

python tests/run.py        # 179 项断言：核心引擎 / docx 端到端 / PDF 真清洗+还原 / 审计闭环 /

                           #   低置信度复核 / OCR 容错与纠错 / 网页 / GUI·Web 类型开关

python selftest.py         # 63 项原有自检：PDF 真清洗、doc 二进制、跨文件一致等

```


---

## 十一之二、大批量运行与可靠性（r171 / r173 / r178 / r196 / r197）

> **r178 起 GUI 也已内置「短生命周期子进程分片」**：拖入大批量（≥100 文件/目录，r196 起阈值可配置）会自动拆成独立子进程处理，进程退出即归还 native 内存，**基本消除**了此前长驻进程内存累积退化（拖数千文件卡死 / 弹错零产出）。常规大批量无需手动分批；命令行版（CLI）同样内置自动分片。

**大批量自动分片阈值（r196 新增，可配置）**：文件总数 ≥ 阈值即自动启用子进程分片。原硬常量 200 改为可配置，默认 **100**（更保守，常见案卷目录几十~上百文件即享子进程内存安全）。两种覆盖方式：
- CLI：`--batch-shard-threshold N`（如 `--batch-shard-threshold 200` 回到原口径；`--no-batch-shard` 时本参数无效）；
- 配置：`config.json` 的 `batch_shard_threshold` 字段经 `--config-json` 透传。

**尺寸维度分片（r197 新增，可配置）—— 修掉「几个扫描件比 200 个小文本还重」的不合理**：分片决策与切分粒度从此**同时看数量与体积**，不再只看文件数。
- **gating 尺寸阈值** `batch_shard_size_mb`（默认 **1024 MB**）：目录输入累计体积 ≥ 此值也强制进入分片模式。少数巨文件（如 3 个 500MB 扫描件 = 1.5GB）即便数量远低于 100，也不再留在父进程内累积 native 内存。
- **per-chunk 尺寸预算**（默认 **1 GB**）：进入分片模式后，单目录不再「整目录一子进程长驻」——沿 `os.walk` 累计（文件数预算 ≤100 且体积预算 ≤1GB），超预算即切下一片。巨型目录（如 300×5MB=1.5GB）会被拆成多个短命子进程，单片内存有界、单片失败只重跑一片。
- 覆盖方式：CLI `--batch-shard-size-mb N`（如 `--batch-shard-size-mb 512` 更保守、`--batch-shard-size-mb 2048` 更激进；`--no-batch-shard` 时无效）；配置 `config.json` 的 `batch_shard_size_mb` 字段经 `--config-json` 透传。
- 代价：单目录被切多片时模型每片加载一次（轻微重载开销），换取内存有界 + 故障隔离，trade-off 合理。调低预算更低内存但重载更频，调高则单片更高峰内存（低内存机有 OOM 风险）。

调低阈值/预算更早切子进程（低内存机更安全，代价是子进程模型重载开销），调高则更晚分片；无论怎样，进程内产物与分片产物均逐字节一致（分片路径字节级一致，见 r174）。

极端长时程任务或低内存机器下若仍遇停滞，可按以下兜底处理：

### 推荐做法（兜底，零改配置）

1. **分批（兜底）**：GUI/CLI 均已自动分片，常规无需手动分批；若遇超长任务或低内存机，仍可按年份 / 案卷分批，每批 ≤ 一个目录（几十个文件）。
2. **用 CLI 版**：`不动脱敏_CLI.exe redact -i <目录>`，命令行输出直接可见，卡住能立刻发现。
3. **释放内存**：跑批前关掉浏览器 / 虚拟机；8GB 机建议把 Windows 页文件调大。
4. **必要时压线程**（需按本机实测确认收益，不改变默认行为）：

   ```bat
   set RCS_ORT_INTRA=1
   set OMP_NUM_THREADS=1
   ```

### 诊断能力（默认开，随补丁送达）

安装目录 `log/` 下会生成三个文件，卡死后请把它们一起提交排查：

| 文件 | 内容 | 隐私 |
|---|---|---|
| `运行心跳.txt` | 时间戳 / 已完成数 / 总数 / 阶段（start·progress·done） | **零原文**，不含文件名与案卷内容 |
| `卡死堆栈.log` | faulthandler 每 300 秒一次全线程 Python 栈 | 仅源码行与函数名，不 dump 局部变量值 |
| `诊断错误.log` | windowed 打包下 stderr 的落盘副本 | 与原有日志同口径，不再被 devnull 吞掉 |

外部看门狗可轮询 `运行心跳.txt`：只要心跳时间戳持续推进即视为存活，
超过阈值未推进即可判定卡死并**在进程级 kill 重启**（Python 无法中断卡在
C++ 里的线程，`ThreadPoolExecutor` 的 `future.result(timeout=)` 也救不了）。

### 可选加固开关（默认关，零行为变化）

| 环境变量 | 作用 | 代价 |
|---|---|---|
| `RCS_DIAG=0` | 完全关闭诊断三件套 | 失去卡死定位能力 |
| `RCS_DIAG_DUMP_SEC=N` | 栈转储间隔秒数（默认 300，`0` 只保留致命信号转储） | 间隔越短落盘越频繁 |
| `RCS_SERIAL_OCR=1` | 把并发 OCR 推理串行化，规避 8GB 机上多线程调用同一 onnxruntime session 的 barrier 死锁 | **实测吞吐代价约 2.11× 耗时**（4 线程模拟负载，预热 1 + AB/BA 7 次中位数）；默认关闭，仅大批量卡死场景按需开启 |

> C1 推理锁按项目速度轮口径实测：开关 on/off 识别输出**逐字节相等**、
> 并发度 4→1、置换检验结论一致。它**不是提速优化**，不宣称任何性能收益。

### 可靠性门禁

```bash
python tests/soak_memory.py            # 内存水位曲线断言（默认 120 合成文件）
python tests/soak_memory.py --files 300
python tests/run.py                    # 第 68 节静态契约断言 + 心跳/离线红线
```

`soak_memory.py` 合成假数据走真实链路，每 N 个文件采一次进程 commit，断言后半段内存中位数不持续创新高——专抓「越跑越涨」的累积型退化，分钟级、零联网、零真实案卷。

---

## 十二、已知限制


1. **识别率不可能是 100%**（同类商业工具官方口径也只有 80%~90%）。导出前必须人工复核报告里的「低置信度命中」与「需人工复核项」。

2. `.doc` / `.wps` 是二进制等长替换，只在 UTF-16LE 文本区生效，且只能在偶数字节偏移处对齐命中；奇偏移会漏，务必抽查。

3. PDF 扫描页依赖 OCR，手写体与低清扫描件识别率明显下降。

4. 映射表是还原的唯一凭据，加密后丢密码无法恢复，请本机妥善保管。

5. 纯 LLM「一键脱敏」类做法（无规则兜底）误报密度高，本工具刻意走「规则 + 词典 + 可选 NER」分层；识别率仍不可能是 100%（同类商业工具官方口径约 80%~90%）。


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

├── 不动脱敏_GUI.bat / 不动脱敏_CLI.bat

└── pack_src.py            生成不含依赖的最小源码包

```


更多架构细节见 [ARCHITECTURE.md](ARCHITECTURE.md)。


## 附录 A：机器可读报告与集成契约（r163）


> 全部能力均为**本地**，不引入任何联网调用；本节为**静态契约描述**，工具不提供在线端点、也不生成 spec 文件，以免破坏「完全离线」最高目标。


### 1. 机器可读报告（`--json-report`）


```bat

不动脱敏_CLI.bat redact -i "D:\案卷\2026某某案" --json-report "D:\out\report.json"

```


默认**关闭**，显式传入路径才额外写出一份 `acala.report.v1` JSON；既有 txt

报告与所有脱敏产物**逐字节不变**。JSON 只含计数、状态、固定标识与文件

sha256：


| 字段 | 含义 |

|---|---|

| `schema` / `tool` / `version` | 固定标识与版本 |

| `counts` | total / ok / failed / skipped |

| `detected_by_type` / `review_by_type` / `suspect_by_type` | 各类型**条目数**（不含条目内容） |

| `audit` | 产物自检与结构残留自检的各类计数 |

| `files[]` | 索引、源文件名、ok/skipped、替换数、自检状态、需人工复核布尔、产物 sha256 |


**零原文口径**：不写实体原文、假名、映射表或低置信明细；源文件名按 basename 保留（文件名含敏感信息请先改名）。`write_machine_report()` 走原子写，失败不留半成品。


### 2. CLI 契约


- `redact -i <路径>`：`-i` 可重复传多个文件/文件夹；产物写到源文件夹父目录

  同级，保持子目录树形；完整参数见 `--help`。

- `restore -i <产物> -m <映射表> [-p 口令]`、`audit -i <输出根>`、

  `integrity -i <输出根> [--verify]`、`eval [--self-test | --engine]`、

  `types`、`materials`、`web`、`gui` 为独立子命令。

- **退出码**：`0` = 至少一份成功或输入为空；`1` = 存在失败文件 / 参数错误 /

  附加报告写出失败；被用户取消属可恢复中断（无半成品）。脚本编排请以退出码

  判定，不要解析中文控制台输出（Windows 控制台编码为 GBK）。

- 批处理示例：在 `for` 循环中逐个调用 CLI，把 `--json-report` 指向按批次

  编号的文件，再按 `counts.failed` 与 `files[].needs_review` 汇总即可；无需

  守护进程、无需数据库。


### 3. 本地 HTTP 路由（仅网页端 `web` 子命令本机监听）


`POST /api/redact`、`/api/restore`、`/api/path`、`/api/integrity`、

`/api/clipboard`、`/api/review_map`、`/api/review_export`、

`/api/review_progress_save`、`/api/review_progress_restore`；

`GET /api/download?job=<id>`。全部仅本机可达、零遥测；路由表以本节为准，

升级时同步更新。


## 附录 B：合规口径说明（r164）


工具默认按**「执法案卷流转 / 对外提供」**场景工作：案号、执法人员姓名与

执法证号默认脱敏，且默认不生成映射表、产物不可还原。这是本项目 r93 起的

既定口径，本轮明确**不回退**该口径。


最高人民法院 2026-01-08 就**「上网裁判文书公开」**场景明确：当事人姓名、

法人及其他组织名称作隐名处理，而依法履职的审判人员、法官助理、书记员

姓名以及案号**不作隐名**，误隐「显属不当」。该口径与上述案卷流转场景是

**用途差异**，不是对错关系。


为此提供显式可选预设（默认不启用）：


```bat

不动脱敏_CLI.bat presets

不动脱敏_CLI.bat redact -i "D:\案卷\某某案" --preset public_doc

```


| 预设 | 用途 | 行为 |

|---|---|---|

| `casefile`（默认） | 执法案卷流转 / 对外提供 | 沿用默认实体集与策略，案号与执法人员信息脱敏 |

| `public_doc` | 上网文书公开 / 信息公开 | 从实体集移除审判人员姓名、执法证号与案号，当事人改用公示隐名（保留姓氏＋某，不可还原），并在报告中附口径说明 |


`public_doc` 只在内存里调整实体开关与策略，不新增配置字段、不落盘、

不联网；默认报告与全部产物逐字节不变。

**本工具仅提供技术配置，不作合规认定**，最终以主管部门要求与本单位制度为准。"""

WHATSNEW_DOC = r"""
# 不动脱敏 —— 更新记录（What's New）

> 只记**功能改动**（新特性 / 行为变化 / 影响用户的 bug 修复）；零改动轮（速度审计、
> 压测、搜索调研）与纯清理 / 纯测试内容不记。背景、根因与实测数据见项目迭代日志。
> 版本号规则：`1.0.<修订号>-<日期>`，修订号只增不减；个别修订号可能无功能条目
> （属零改动轮，不在此罗列）。

## v1.0.119-20261115（r235）

- 依赖安全自检加固（dep_audit）：新增 ONNX / onnxruntime 生态 CVE 判定基线。登记 CVE-2026-0994 / 44512 / 14647 / 115922（模型解析类）与 CVE-2026-93753 / 102276（onnxruntime 的 JS 打包路径依赖），按本产品威胁模型逐条判定**不受影响**（完全离线 + 只加载随包分发、哈希校验的自带受信模型，从不解析用户上传模型；涉事 JS 依赖不在 Python 发行线）。关于页「依赖安全自检」新增 onnxruntime 一行；判定重评估触发条件已固化（新增外部模型加载能力时须重审）。

## v1.0.118-20261115（r231）

- 修复 thulac 中文 NER 本地模型包路径死路径（ISSUE-2026-11-14-01）：`ThulacNER` 此前只在 `model_dir/thulac_models` 查本地模型，而 `default_model_dir` 已解析到 ONNX 子目录（models/cluener_onnx），导致工程自带 `models/thulac_models` 副本永远不被命中（沦为约 487MB 死路径）。改为向上回退到 `models` 根命中，并抽出可单测的 `_resolve_thulac_path` 静态方法；新增 `test_r231_thulac_override_path` 离线断言（4/4 通过）。默认链路（thulac 默认关）产物 e2e digest 逐字节不变；纯路径解析修正，不改动任何脱敏逻辑、不新增配置字段。

## v1.0.117-20261114（r226）

- 新增合规审计证据导出包（`evidence bundle -m <台账> -o <目录> [--reports-dir <dir>]`，默认关）：把 r222 审计台账（防篡改操作日志）与派生的「处理活动记录（分类型计数/时间跨度/策略快照/完整性哈希）」及可选 report_json 副本组装成审计员可直接采信的证据包——含 `ledger.jsonl`（原样复制的操作日志）、`processing_activity_record.json`（派生处理活动记录）、`reports/`（可选 report_json 副本）、`manifest.json`（证据清单：逐条类型/来源/sha256/收录时间 + 包级 sha256 + 证据链完整标记 + 合规条款映射）、`bundle.sha256.txt`（包级摘要）。零原文零假名（仅含计数/策略/哈希/时间/路径）；纯附加、不进 pipeline、不增配置字段、默认链路产物逐字节不变。法规映射：GB/T 35273 修订草案「处理活动记录」由「宜建立」升级为「应妥善记录」（类型/数量维度）、GB/T 46903-2025 §4.2.2「未经篡改的原始记录」+ 证据哈希/时间/类型登记、§4.2.5 电子审计底稿、PIPL 第五十六条（保存期不少于 3 年、举证倒置）。`test_r226_evidence_bundle` 12 项断言全过（聚合计数正确/零原文/CLI 口径），真实案卷端到端冒烟通过（12 类分类型计数、链式完整），默认链路 e2e digest 逐字节不变。

## v1.0.116-20261114（r222）

- 新增脱敏处理审计台账（`redact --audit-ledger <路径>`，默认关）：每次批处理向指定 JSONL 台账追加一条**只增不改**的「处理情况记录」——时间、工具版本、策略快照（策略名/启用类型/关键开关）、输入根哈希、输出文件哈希、分类型检测计数、文件计数、审计计数、映射表 sha256（不含内容）；记录间以**链式哈希**（每条含 prev_hash）防篡改，配套 `ledger -m <台账> --verify` 校验全链完整性、`--export` 导出只读证据副本。零原文零假名（只含计数/策略/哈希），台账不写入输出树（默认产物逐字节不变）。法规映射：GB/T 46903-2025（2026-07-01 已实施）要求建立「处理情况记录」等合规审计证据体系且证据须未经篡改、GB/T 35273-2020 11.7(d) 防篡改要求。纯附加不改 pipeline、不增配置字段；分片批处理模式显式提示不写台账（该路径无完整报告对象）。`test_r222_audit_ledger` 11 项断言全过（链式校验/篡改断裂/零原文/CLI 口径），默认链路 e2e digest 逐字节不变。

## v1.0.115-20261114（r218）

- 新增 `stats` 子命令（映射表分类型统计，只读、零原文）：`MappingStore.summary_by_type` 早已具备分类型计数能力但无任何界面入口，用户为回答「这批材料脱敏了多少人 / 多少地址」只能打开含全部原文与假名的最高密级映射表手数。现以 `stats -m <映射表> [-p 口令] [--json out.json]` 直接输出分类型计数、不同实体总数、人工补录条数与映射表文件哈希；输出只含类型 / 中文标签 / 计数 / 哈希，绝不输出原文、假名或任何条目内容，只读打开不改动映射表，纯标准库零联网。与 integrity / evalkit 同构（独立模块 + CLI 转发），不进 pipeline.run、不新增配置字段、不碰默认链路；配套 `test_r218_map_stats` 13 项断言全过（含零原文零假名泄漏、加密表口令拒绝 / 通过、JSON 口径），默认链路 e2e digest 逐字节不变。

## v1.0.114-20261114（r215）

- 命令行帮助中文化（补做 r202 中文硬约束）：`redact/cli.py` 的 `build_parser` 改用 `ChineseArgumentParser`（覆盖 `format_usage`/`format_help`，把 argparse 运行时生成的 `usage:`/`options:`/`positional arguments:`/`show this help message and exit` 等价翻为中文），主解析器与全部子命令统一走中文框架文本；`tests/zh_guard.py` 硬性门禁现 0 违规。纯文本渲染改动，解析逻辑零变化，默认链路 e2e digest 不变。

## v1.0.113-20261114（r213）

- PDF 危险注释剥离升级（J3 安全加固深化）：r209 仅剥 Link 注释，经 r212 系统审计发现文本型注释（FreeText/Text/Stamp/Comment，凡 `/Contents` 非空即含 PII 文字）与 FileAttachment 注释（内嵌文件可能含 PII 字节）同样随 `add_page` 残留泄漏。`_strip_dangerous_annotations` 现一并剥离 Link/FileAttachment（一律）与文本型非空注释，且删除 FileAttachment 后内嵌文件随之脱钩；`restore_pdf` 仍保留原始结构（不剥离）。`residual_scan` 新增 `file_attachment_count` 独立计数并纳入 `has_residual` 判定，防御纵深。默认链路 e2e digest 因真实案卷无此类注释而逐字节不变。配套回归测试 `test_r213_strip_dangerous_annotations` 全过。

## v1.0.112-20261114（r209）

- PDF 超链接(Link)注释剥离（J3 安全加固）：脱敏重写产物现强制移除页面超链接注释，防止 URI 中 PII（如 `http://…/张三/…`）经注释字典泄漏——此前全量重写会天然剥离元数据/书签大纲/嵌入文件，却漏掉随 `add_page` 携带的 Link 注释；`residual_scan` 同步新增 Link 注释检测作为防御纵深。默认链路 e2e digest 因真实案卷无超链接而逐字节不变。配套回归测试 `test_r209_strip_link_annotations` 全过。

## v1.0.111-20261114（r201）

- `_stable_seq` 碰撞加固：假名派生 seq 由「sha256 头 4 字节模 2^31-2（≈2^31 空间）」扩为「头 8 字节模 2^63-1（≈2^63 空间）」。r200 搜索轮实证原方案在单案件文件夹累积 ≥5.5 万同类型不同实体时约 50% 概率撞同一 seq→同一假名，且分片文件模式跨子进程时 `_used` 重试兜底不生效、表现为不同真实人共用同一假名的错误合并；8 字节方案 20 万+ 实测 0 碰撞。纯算术派生、无随机源，不破坏 r198 跨进程确定性；默认链路 e2e digest 因 seq 值变化刷新（属刻意合理变更，已复现稳定）。

## v1.0.110-20261114（r198）

- 批内匿名化一致性修复：`MappingStore.get_or_create` 的假名派生 seq 由「进程本地发现顺序计数器」改为按实体 sha256 确定性派生（`_stable_seq`），修复大批量跨分片同一真实人被打成两个不同假名、破坏批内匿名化一致性的问题，恢复「分片不改脱敏结果」的字节级承诺；默认链路 e2e digest 因确定性 seq 刷新（属刻意合理变更，已复现稳定）。

## v1.0.109-20261114（r197）

- 大批量分片加尺寸维度：gating 新增 `batch_shard_size_mb`（默认 1024MB，体积超阈值也强制分片）；per-chunk 尺寸预算（默认 1GB，巨型目录沿 os.walk 切多片，单片内存有界 + 故障隔离）；CLI `--batch-shard-size-mb` 与 config.json 透传。

## v1.0.108-20261114（r196）

- 大批量自动分片阈值从硬常量 200 改为可配置：新增 `RedactConfig.batch_shard_threshold`（默认 100，较原 200 更保守，常见案卷目录几十~上百文件即享子进程内存安全）；CLI `--batch-shard-threshold N` 与 `config.json` 均可覆盖，`--no-batch-shard` 时本参数无效。GUI/CLI 共用同一判定单源（`batch_runner.should_shard`）；进程内与分片产物逐字节一致。零新增依赖、默认链路零变化。

## v1.0.106-20261114（r192）

- `--candidate-review` 交互式批量裁决遇到 **Ctrl-C（KeyboardInterrupt）/ stdin EOF（EOFError）** 时优雅收尾（打印「已中断、可断点续裁」、置 quit 返回），不再 traceback 逃逸到调用方；`peek` 单篇异常（如候选 sample 文档被移走）按可观测跳过（仅异常类型名、零原文零明细、计入 peek_failed/skipped、不中断整轮、不写决策）。决策仍逐条增量落盘零丢失、断点续裁不重不漏。默认脱敏链路零变化、完全离线、零新增依赖。

## v1.0.105-20261114（r188）

- #369 复核链路补齐「好用」一环：新增 `eval --candidates <root> --candidate-review` 交互式批量裁决。逐个展示 masked+类型+出现次数+按偏移从只读案卷原位抽取的原文（原文仅进 stdout 运行时内存态、绝不落盘），人工 y/n/s/q 裁决 keep/discard/稍后/退出；决策增量写 `golden_decisions.jsonl`（仅 key+keep 零明文），支持断点续裁（已决策项跳过），未识别输入 fail-closed 按「稍后」不默认 keep。完全离线、纯 CLI、零新增依赖，默认脱敏链路逐字节不变。

## v1.0.104-20261114（r185）

- 修复候选抽取静默吞异常：`golden_candidates.extract_candidates` 原 `except Exception: continue` 会吞掉检测后端异常，若 NER 系统性失败会产出空/残缺候选清单却无任何信号，误导 `eval --real` 真实召回结论。改为可观测化：失败篇相对路径收集进 `failed_docs`，异常类型名进运行时 stderr（不落盘、不含原文/明细），单篇失败不中断整批。
- fail-closed 加固：`run_finalize` 检测到失败篇时**拒绝写残缺 `golden_manual.jsonl`**（`written=False`），CLI 相应分支返回非 0 并提示修复检测环境后重试，杜绝基于不完整 occurrence 下召回结论。默认脱敏链路零变化。

## v1.0.103-20261114（r184）

- 解阻塞 #369 黄金集人工复核「链路第一环断裂」：新增 `redact/golden_candidates.py`，提供「真实案卷 → 引擎初筛候选 → 按 (类型,sha256) 去重 → 零明文复核清单 → 人工裁决 → 回展全量 occurrence → `golden_manual.jsonl`」闭环，`eval --real` 可直接消费得真实召回。全程完全离线、清单/决策/manual 三处**零原文落盘**（只记偏移+短指纹+等长掩码），peek 按偏移从只读案卷原位取原文、仅进 stdout 内存态。
- 修复 `eval --real` / `--real-manifest` / `--real-json-out` 从 CLI 顶层 parser 进不去的 parse bug（cli.py 的 eval 子命令补齐声明，与 evalkit 对齐）；新增 `eval --candidates / --candidate-peek / --candidate-finalize` 三个复核入口。默认脱敏链路逐字节不变。

## v1.0.102-20261114（r180）

- 依赖安全自检加固（dep_audit）：新增 version.json `origin` 来源校验——按已知合法 PDFium 源构建标记（pdfium / sourcebuild / chromium / toolchained / pdfium-binaries）做启发式来源确认，结果进 `PdfiumStatus.provenance` / `provenance_ok`，仅诊断提示、不阻断主链路、不改变 CVE 判定。
- 关于页安全披露澄清「两套坐标系」：CVE 基线均为 PDFium build 号（chromium 坐标系），与 pypdfium2 版本号（如 5.15.2）属两套坐标系、不可直接比较；关于页头部状态行显式标注 build 号与来源，消除历史混淆。零 CVE 基线数字改动。

## v1.0.101-20261113（r178）

- GUI 版 exe 补齐「短生命周期子进程分片」（直击大批量卡死根因）：此前只有 CLI 版走 batch_runner.run_sharded，GUI 版进程内跑 pipeline.run，拖大批量（如数千文件）会重演 native 内存累积退化（卡死/弹错零产出）；现 GUI 大批量（≥200 文件/目录）自动走分片，进程退出即归还 native 内存。
- 关键设计：GUI 是 windowed exe（子进程 stdout→devnull 会使看门狗/进度心跳失效），分片子进程强制改用同目录 console 兄弟 exe（不动脱敏_CLI.exe）；无该 exe 时自动退化为进程内处理。跨进程用 `md5(inputs)` 对齐子进程报告 `_batch_report_<md5>.json`（只记整数/路径，零原文），父编排器据此回收 replaced_total/ok_count/映射表。新增 ShardedReport 适配器，复用现有弹窗与进度条代码（零改动）。cancel 透传至看门狗与逐文件前置检查。
- CLI 侧 `_should_shard` 委托 batch_runner.should_shard 单源；config_json 子进程分支写回标量汇总。

## v1.0.100-20261113（r177）

- 修复桌面版 1.0.99 实机崩溃：r176 新增的 `pptx_handler.py` 漏同步进分发目录，导致 `from .formats import pptx_handler` 在 `_dispatch` 顶层导入即 `ImportError`、整批零产出；并在 `formats/__init__.py` 末尾显式导出全部 handler，根治「漏同步即崩溃」隐患（缺失文件由桌面同步覆盖补全）。
- 脱敏日志文件每条加毫秒级墙钟时间戳（此前文件行完全无时间，只有显示端 `[耗时s]` 前缀，逐条追溯时间线困难）。
- GUI 复核 tab 改用 `QScrollArea` 包裹，窗口较矮时底部控件不再被截断（与脱敏 tab 一致）。

## v1.0.99-20261113（r176）

- 复用重构与结构清理：抽 `redact/formats/_common.py` 承载 `ensure_dest_dir`/`local_name` 单源工具，10 个老 handler（docx/pptx/xlsx/image/ofd/ole/pdf/rtf/txt）统一改用，消除重复样板；`LengthMismatchError` 从 ooxml_text 迁入中性 `_common`（ooxml_text re-export 兼容）；EML 复用既有 `txt_handler.redact_text_in_memory` 纯文本脱敏核心；HTML `clean_metadata` 修正 `HTMLParser` 缺 encoding 导致的非 ASCII 双重编码。
- SVG / HTML 安全硬化（新增开关，默认关）：`RedactConfig.strip_active_content` 开启后剥离 `on*` 事件属性、`javascript:`/`vbscript:`/`data:text/html` 伪协议、以及资源型标签（img/image/iframe/link/script 等）的 HTTP(S)/FTP/相对协议外链资源属性；`<a>` 正常导航外链与 `data:` 内嵌图像不剥，默认关零产物变化。
- 格式覆盖补齐：OpenDocument（ODT/ODS/ODP）、HTML/HTM、EML 邮件、SVG、通用 XML 五项格式支持，复用 lxml + 标准库 + ZIP，零新增依赖；ODF/HTML 内嵌图片与 meta 作者清理，SVG/HTML 跳过 `<script>`/`<style>`，EML 邮件头与地址本地名掩码、MIME 结构保留。配套回归测试全过。
- 输出约定变更（文件夹产物镜像树逐段加 `_脱敏`）：文件夹模式产物落到源文件夹父目录 `<源文件夹名>_脱敏/`，**每个目录与文件**都加 `_脱敏` 后缀（根目录名已带后缀不变）；`pipeline.plan()` 镜像树逐段加后缀 + `batch_runner._canonical_dir_output` 沿祖先上爬对齐，源目录残留的上一轮产物（旧 `_脱敏` 目录、报告、映射表）自动跳过、不会二次脱敏。该行为随 v1.0.99 引入、现经 v1.0.101 分发（CLI/GUI 一致）。

## v1.0.98-20261113（r174+r175）

- 格式覆盖补齐（r175）：DOCX 公式 OMML `m:t` 文本等长脱敏；OFD 内嵌图片（印章/证件照/扫描页）像素级涂黑；XLSX 内嵌图片脱敏；多页 TIFF 逐帧全帧脱敏；新增 RTF 富文本脱敏（复用 rich_text 控制字保留脱敏器，仅脱文本跑、保留结构）。配套回归测试全过。
- 修复跨进程/分片假名非确定性（r174）：确保同原文→同假名在分片与进程内路径一致（e2e digest 不变）。

## v1.0.97-20261113（r173）

- 大批量短生命周期子进程分片（直击卡死根因）：新增 redact/batch_runner.py，对 ≥200 文件的大批量自动拆为「以目录为单元」的子进程（模型只加载一次后即退出，native 内存随进程归还操作系统），配进度心跳看门狗与目录级超时降级逐文件兜底；产物字节级与原进程内路径一致，纯 app/redact 改动、随补丁即时送达已发行 exe 的 CLI 侧。
- 修复两处分片缺陷：_process_file 的 --no-ocr 重试标志曾污染 -i 取值（触发 argparse 误判）、目录分片降级曾把目录路径误传给只处理文件的 _process_file；状态文件改为单一权威来源（files 记每文件结果、dirs 仅作重启跳过标记）。
- CLI 新增 --batch-shard / --no-batch-shard / --config-json 三个开关（大批量默认自动启用分片）。

## v1.0.96-20261113（r171）

- EXE 批量卡死可观测性：新增 `redact/diagnostics.py`，经统一入口 `redact/cli.main()` 随补丁送达已发行 exe（三条入口 GUI/CLI/web 均经此入口）；faulthandler 全线程栈定时转储（默认 300s）到 `log/卡死堆栈.log`、windowed 下 stderr 从 devnull 重定向到 `log/诊断错误.log`，卡死时栈与报错不再被静默吞掉；`log/运行心跳.txt` 零原文记录 `done/total/phase` 进度点（文件名/原文均不落盘），外部看门狗可据此区分「卡住」与「跑完」；`RCS_DIAG=0` 完全关闭、`RCS_DIAG_DUMP_SEC` 调间隔，`atexit` 幂等清理。
- 推理期并发死锁防御（默认关显式开关，不擅改默认链路）：`redact/formats/ocr.py` 新增独立于 `_ENGINE_LOCK` 的 `_INFER_LOCK`，`RCS_SERIAL_OCR=1` 时把 `session.Run()` 串行化以防 3 路并发 OCR 触发 native barrier 死锁；实测开启后并发度 4→1、吞吐代价约 2.1× 耗时，故默认保持关闭、零产物变化。
- 顺带修复 r170 遗留的图片 OCR 文字版 `SidecarLeakError` NameError（导入被误移进内层函数致外层不可见，19 个图片用例全 FAIL，全量回归现 1660/0/0）。

## v1.0.95-20261112（r170）

- Office 文档内嵌图片脱敏（H2）：docx 的 `word/media/*` 现接入图片 OCR 涂黑核心，照片/扫描图里的姓名、身份证号等被像素级脱敏；`.doc` 二进制图片经 `--use-com` 转换路径（.doc→docx→脱敏图片→转回 .doc）一并覆盖，不再「图片跳过」。
- OLE2（.doc/.wps）脱敏性能修复（H1）：不再把整文件当上千万字符文本丢给 NER；只把「含中文或长度≥8 的字母数字」连续段送识别，8~29MB 照片拼版文档从跑满 1200s 卡死降到秒级，等长替换不变量不变。
- 抽取图片脱敏内存核心 `_redact_image_obj`，独立图片文件 / docx 内嵌图片共用，独立图片 OCR 文字版逻辑不变。

## 早期版本（v1.0.1–v1.0.93）

基础能力在此区间累计完成：规则 + NER 双引擎（词典 / thulac / ONNX BERT 三种后端离线可用）、PDF 三模式（clean / raster / overlay 真清洗）、OCR 词级涂黑与质量门控、加密映射表（AES-256-GCM）与跨文件一致假名、脱敏后审计、交互式人工复核工作台、材料类型自动路由（27 类）、机器可读报告与集成契约、场景化隐名预设（casefile / public_doc）、PDF 取证级结构残留自检、多格式覆盖（Doc / PDF / OFD / XLSX / 图片 / RTF 等 18 种）、大批量卡死可观测性诊断。完整逐轮记录见项目迭代日志。"""
# @pack-docs-end@








def _doc_bases() -> List[str]:
    """查找文档的根目录候选：源码模式为工程根，打包模式首选 exe 同级。"""
    here = os.path.dirname(os.path.abspath(__file__))
    bases = [os.path.dirname(here)]  # 源码：工程根；目录版：app/
    if getattr(sys, "frozen", False):
        # exe 同级允许用户自行放入文档覆盖内嵌副本（目录版时 app/ 下没有）
        bases.insert(0, os.path.dirname(os.path.abspath(sys.executable)))
    return bases


def _read_doc(filename: str, embedded: str) -> str:
    """读文档：本地文件优先，缺失 / 不可读时回退内嵌副本（不抛异常）。"""
    for base in _doc_bases():
        path = os.path.join(base, filename)
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    return fh.read()
        except OSError:
            continue
    return embedded


def readme_text() -> str:
    """使用说明（README）。"""
    return _read_doc("README.md", README_DOC)


def whatsnew_text() -> str:
    """更新记录（WHATSNEW）。"""
    return _read_doc("WHATSNEW.md", WHATSNEW_DOC)


def summary_text(version: str = "") -> str:
    """关于页头部的署名 / 版权摘要（含版本号与随包 PDFium 安全基线）。

    r128：最后一行由 dep_audit 只读本机 ``version.json`` 生成，不联网、
    不写文件；读取失败也只显示「无法判断」，绝不让关于页打不开。
    r235：追加 onnxruntime 一行（ONNX 生态 CVE 判定，同为只读、零联网）。
    """
    from .dep_audit import read_onnx_status, read_pdfium_status

    title = "不动脱敏"
    if version:
        title = f"{title}  v{version}"
    return "\n".join((
        title,
        f"作者：{AUTHOR}",
        COPYRIGHT,
        "本工具完全离线运行，不联网、不回传任何数据。",
        read_pdfium_status().note,
        read_onnx_status().note,
    ))
