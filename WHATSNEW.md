# 不动脱敏 —— 更新记录（What's New）

> 只记**功能改动**（新特性 / 行为变化 / 影响用户的 bug 修复）；零改动轮（速度审计、
> 压测、搜索调研）与纯清理 / 纯测试内容不记。背景、根因与实测数据见项目迭代日志。
> 版本号规则：`1.0.<修订号>-<日期>`，修订号只增不减；个别修订号可能无功能条目
> （属零改动轮，不在此罗列）。

## v1.0.124-20261115（r261 · 2026-11-15 22:58:00）

- 网页版临时目录用完即清：上传脱敏、映射还原、复核台载入、复核台执行、复核进度载入五个接口，此前会把上传的未脱敏原件与含原文明文的映射表写进系统临时目录后不再清除，导致脱敏后的明文在磁盘上长期残留并逐次累积。现改为这些接口运行结束后立即清除其临时目录（异常中断同样清除），使脱敏工具自身不再成为明文泄漏面。默认链路产物逐字节不变。

## v1.0.123-20261115（r259 · 2026-11-15 22:30:00）

- pypdf 安全下限自检从 6.21.0 收紧到 6.21.3：r258 情报核查发现 2026-11 新公告 4 个 DoS 类 CVE（CVE-2026-119206/119207/119208/119209）修复于 6.21.3，旧下限会对 6.21.0 至 6.21.2 误报安全；关于页「依赖安全」状态现以新下限判定。本机锁定 6.21.4 已含全部修复，默认链路产物逐字节不变。

## v1.0.122-20261115（r244 · 2026-11-15 21:20:00）

- 残扫计数分布可视化：PDF 取证级结构残留自检此前只给逐文件文本摘要，多文件批次难一眼看清「哪类残留最集中」。现对检出结构残留的 PDF，在报告该段每份文件摘要后新增一行文本条形「计数分布」（注释 / 超链接 / 附件注释 / 嵌入文件 / 增量段 / 表单值 / 脚本 / OCG图层），条长按相对峰值等比缩放、每项至少一格，只含计数与固定标签、零原文。清洁案卷不触发，默认链路产物逐字节不变。

## v1.0.121-20261115（r240 · 2026-11-15 20:52:00）

- 关于页内嵌文档同步 README 英文名：GUI「关于」页此前只显示「不动脱敏」，与 README 标题「不动脱敏 Acala」不一致。现把最新 README/WHATSNEW 内嵌进 `about.py`，关于页同步显示英文名 Acala。纯文案同步，不涉及任何脱敏逻辑，默认链路产物逐字节不变。

## v1.0.120-20261115（r239 · 2026-11-15 10:54:35）

- 识别能力降级可观测化：NER 后端运行时推理异常此前仅记日志后忽略，流程「看起来成功」但识别覆盖率已下降，用户无从察觉漏脱。现按既有的 OCR 降级范式，把异常降级事件计数并汇入 `脱敏报告.txt` 新增的「识别能力降级提示」段与机器可读报告 `degraded_ner` 字段，提示重点人工核对或修复环境后重跑。批处理不中断、规则与词典兜底照常工作；计数只含固定文案与数量，绝不含原文、假名或异常详情。正常路径不触发，默认链路产物逐字节不变。

## v1.0.119-20261115（r235 · 2026-11-15 01:13:28）

- 依赖安全自检加固（dep_audit）：新增 ONNX / onnxruntime 生态 CVE 判定基线。登记 CVE-2026-0994 / 44512 / 14647 / 115922（模型解析类）与 CVE-2026-93753 / 102276（onnxruntime 的 JS 打包路径依赖），按本产品威胁模型逐条判定**不受影响**（完全离线 + 只加载随包分发、哈希校验的自带受信模型，从不解析用户上传模型；涉事 JS 依赖不在 Python 发行线）。关于页「依赖安全自检」新增 onnxruntime 一行；判定重评估触发条件已固化（新增外部模型加载能力时须重审）。

## v1.0.118-20261115（r231 · 2026-11-15 00:17:34）

- 修复 thulac 中文 NER 本地模型包路径死路径（ISSUE-2026-11-14-01）：`ThulacNER` 此前只在 `model_dir/thulac_models` 查本地模型，而 `default_model_dir` 已解析到 ONNX 子目录（models/cluener_onnx），导致工程自带 `models/thulac_models` 副本永远不被命中（沦为约 487MB 死路径）。改为向上回退到 `models` 根命中，并抽出可单测的 `_resolve_thulac_path` 静态方法；新增 `test_r231_thulac_override_path` 离线断言（4/4 通过）。默认链路（thulac 默认关）产物 e2e digest 逐字节不变；纯路径解析修正，不改动任何脱敏逻辑、不新增配置字段。

## v1.0.117-20261114（r226 · 2026-11-14 23:21:30）

- 新增合规审计证据导出包（`evidence bundle -m <台账> -o <目录> [--reports-dir <dir>]`，默认关）：把 r222 审计台账（防篡改操作日志）与派生的「处理活动记录（分类型计数/时间跨度/策略快照/完整性哈希）」及可选 report_json 副本组装成审计员可直接采信的证据包——含 `ledger.jsonl`（原样复制的操作日志）、`processing_activity_record.json`（派生处理活动记录）、`reports/`（可选 report_json 副本）、`manifest.json`（证据清单：逐条类型/来源/sha256/收录时间 + 包级 sha256 + 证据链完整标记 + 合规条款映射）、`bundle.sha256.txt`（包级摘要）。零原文零假名（仅含计数/策略/哈希/时间/路径）；纯附加、不进 pipeline、不增配置字段、默认链路产物逐字节不变。法规映射：GB/T 35273 修订草案「处理活动记录」由「宜建立」升级为「应妥善记录」（类型/数量维度）、GB/T 46903-2025 §4.2.2「未经篡改的原始记录」+ 证据哈希/时间/类型登记、§4.2.5 电子审计底稿、PIPL 第五十六条（保存期不少于 3 年、举证倒置）。`test_r226_evidence_bundle` 12 项断言全过（聚合计数正确/零原文/CLI 口径），真实案卷端到端冒烟通过（12 类分类型计数、链式完整），默认链路 e2e digest 逐字节不变。

## v1.0.116-20261114（r222 · 2026-11-14 22:36:53）

- 新增脱敏处理审计台账（`redact --audit-ledger <路径>`，默认关）：每次批处理向指定 JSONL 台账追加一条**只增不改**的「处理情况记录」——时间、工具版本、策略快照（策略名/启用类型/关键开关）、输入根哈希、输出文件哈希、分类型检测计数、文件计数、审计计数、映射表 sha256（不含内容）；记录间以**链式哈希**（每条含 prev_hash）防篡改，配套 `ledger -m <台账> --verify` 校验全链完整性、`--export` 导出只读证据副本。零原文零假名（只含计数/策略/哈希），台账不写入输出树（默认产物逐字节不变）。法规映射：GB/T 46903-2025（2026-07-01 已实施）要求建立「处理情况记录」等合规审计证据体系且证据须未经篡改、GB/T 35273-2020 11.7(d) 防篡改要求。纯附加不改 pipeline、不增配置字段；分片批处理模式显式提示不写台账（该路径无完整报告对象）。`test_r222_audit_ledger` 11 项断言全过（链式校验/篡改断裂/零原文/CLI 口径），默认链路 e2e digest 逐字节不变。

## v1.0.115-20261114（r218 · 2026-11-14 21:27:16）

- 新增 `stats` 子命令（映射表分类型统计，只读、零原文）：`MappingStore.summary_by_type` 早已具备分类型计数能力但无任何界面入口，用户为回答「这批材料脱敏了多少人 / 多少地址」只能打开含全部原文与假名的最高密级映射表手数。现以 `stats -m <映射表> [-p 口令] [--json out.json]` 直接输出分类型计数、不同实体总数、人工补录条数与映射表文件哈希；输出只含类型 / 中文标签 / 计数 / 哈希，绝不输出原文、假名或任何条目内容，只读打开不改动映射表，纯标准库零联网。与 integrity / evalkit 同构（独立模块 + CLI 转发），不进 pipeline.run、不新增配置字段、不碰默认链路；配套 `test_r218_map_stats` 13 项断言全过（含零原文零假名泄漏、加密表口令拒绝 / 通过、JSON 口径），默认链路 e2e digest 逐字节不变。

## v1.0.114-20261114（r215 · 2026-11-14 19:14:22）

- 命令行帮助中文化（补做 r202 中文硬约束）：`redact/cli.py` 的 `build_parser` 改用 `ChineseArgumentParser`（覆盖 `format_usage`/`format_help`，把 argparse 运行时生成的 `usage:`/`options:`/`positional arguments:`/`show this help message and exit` 等价翻为中文），主解析器与全部子命令统一走中文框架文本；`tests/zh_guard.py` 硬性门禁现 0 违规。纯文本渲染改动，解析逻辑零变化，默认链路 e2e digest 不变。

## v1.0.113-20261114（r213 · 2026-11-14 19:14:22）

- PDF 危险注释剥离升级（J3 安全加固深化）：r209 仅剥 Link 注释，经 r212 系统审计发现文本型注释（FreeText/Text/Stamp/Comment，凡 `/Contents` 非空即含 PII 文字）与 FileAttachment 注释（内嵌文件可能含 PII 字节）同样随 `add_page` 残留泄漏。`_strip_dangerous_annotations` 现一并剥离 Link/FileAttachment（一律）与文本型非空注释，且删除 FileAttachment 后内嵌文件随之脱钩；`restore_pdf` 仍保留原始结构（不剥离）。`residual_scan` 新增 `file_attachment_count` 独立计数并纳入 `has_residual` 判定，防御纵深。默认链路 e2e digest 因真实案卷无此类注释而逐字节不变。配套回归测试 `test_r213_strip_dangerous_annotations` 全过。

## v1.0.112-20261114（r209 · 2026-11-14 19:14:22）

- PDF 超链接(Link)注释剥离（J3 安全加固）：脱敏重写产物现强制移除页面超链接注释，防止 URI 中 PII（如 `http://…/张三/…`）经注释字典泄漏——此前全量重写会天然剥离元数据/书签大纲/嵌入文件，却漏掉随 `add_page` 携带的 Link 注释；`residual_scan` 同步新增 Link 注释检测作为防御纵深。默认链路 e2e digest 因真实案卷无超链接而逐字节不变。配套回归测试 `test_r209_strip_link_annotations` 全过。

## v1.0.111-20261114（r201 · 2026-11-14 22:01:55）

- `_stable_seq` 碰撞加固：假名派生 seq 由「sha256 头 4 字节模 2^31-2（≈2^31 空间）」扩为「头 8 字节模 2^63-1（≈2^63 空间）」。r200 搜索轮实证原方案在单案件文件夹累积 ≥5.5 万同类型不同实体时约 50% 概率撞同一 seq→同一假名，且分片文件模式跨子进程时 `_used` 重试兜底不生效、表现为不同真实人共用同一假名的错误合并；8 字节方案 20 万+ 实测 0 碰撞。纯算术派生、无随机源，不破坏 r198 跨进程确定性；默认链路 e2e digest 因 seq 值变化刷新（属刻意合理变更，已复现稳定）。

## v1.0.110-20261114（r198 · 2026-11-14 12:45:12）

- 批内匿名化一致性修复：`MappingStore.get_or_create` 的假名派生 seq 由「进程本地发现顺序计数器」改为按实体 sha256 确定性派生（`_stable_seq`），修复大批量跨分片同一真实人被打成两个不同假名、破坏批内匿名化一致性的问题，恢复「分片不改脱敏结果」的字节级承诺；默认链路 e2e digest 因确定性 seq 刷新（属刻意合理变更，已复现稳定）。

## v1.0.109-20261114（r197 · 2026-11-14 11:34:35）

- 大批量分片加尺寸维度：gating 新增 `batch_shard_size_mb`（默认 1024MB，体积超阈值也强制分片）；per-chunk 尺寸预算（默认 1GB，巨型目录沿 os.walk 切多片，单片内存有界 + 故障隔离）；CLI `--batch-shard-size-mb` 与 config.json 透传。

## v1.0.108-20261114（r196 · 2026-11-14 10:00:52）

- 大批量自动分片阈值从硬常量 200 改为可配置：新增 `RedactConfig.batch_shard_threshold`（默认 100，较原 200 更保守，常见案卷目录几十~上百文件即享子进程内存安全）；CLI `--batch-shard-threshold N` 与 `config.json` 均可覆盖，`--no-batch-shard` 时本参数无效。GUI/CLI 共用同一判定单源（`batch_runner.should_shard`）；进程内与分片产物逐字节一致。零新增依赖、默认链路零变化。

## v1.0.106-20261114（r192 · 2026-11-14 09:44:36）

- `--candidate-review` 交互式批量裁决遇到 **Ctrl-C（KeyboardInterrupt）/ stdin EOF（EOFError）** 时优雅收尾（打印「已中断、可断点续裁」、置 quit 返回），不再 traceback 逃逸到调用方；`peek` 单篇异常（如候选 sample 文档被移走）按可观测跳过（仅异常类型名、零原文零明细、计入 peek_failed/skipped、不中断整轮、不写决策）。决策仍逐条增量落盘零丢失、断点续裁不重不漏。默认脱敏链路零变化、完全离线、零新增依赖。

## v1.0.105-20261114（r188 · 2026-11-14 08:12:08）

- #369 复核链路补齐「好用」一环：新增 `eval --candidates <root> --candidate-review` 交互式批量裁决。逐个展示 masked+类型+出现次数+按偏移从只读案卷原位抽取的原文（原文仅进 stdout 运行时内存态、绝不落盘），人工 y/n/s/q 裁决 keep/discard/稍后/退出；决策增量写 `golden_decisions.jsonl`（仅 key+keep 零明文），支持断点续裁（已决策项跳过），未识别输入 fail-closed 按「稍后」不默认 keep。完全离线、纯 CLI、零新增依赖，默认脱敏链路逐字节不变。

## v1.0.104-20261114（r185 · 2026-11-14 08:00:02）

- 修复候选抽取静默吞异常：`golden_candidates.extract_candidates` 原 `except Exception: continue` 会吞掉检测后端异常，若 NER 系统性失败会产出空/残缺候选清单却无任何信号，误导 `eval --real` 真实召回结论。改为可观测化：失败篇相对路径收集进 `failed_docs`，异常类型名进运行时 stderr（不落盘、不含原文/明细），单篇失败不中断整批。
- fail-closed 加固：`run_finalize` 检测到失败篇时**拒绝写残缺 `golden_manual.jsonl`**（`written=False`），CLI 相应分支返回非 0 并提示修复检测环境后重试，杜绝基于不完整 occurrence 下召回结论。默认脱敏链路零变化。

## v1.0.103-20261114（r184 · 2026-11-14 07:53:37）

- 解阻塞 #369 黄金集人工复核「链路第一环断裂」：新增 `redact/golden_candidates.py`，提供「真实案卷 → 引擎初筛候选 → 按 (类型,sha256) 去重 → 零明文复核清单 → 人工裁决 → 回展全量 occurrence → `golden_manual.jsonl`」闭环，`eval --real` 可直接消费得真实召回。全程完全离线、清单/决策/manual 三处**零原文落盘**（只记偏移+短指纹+等长掩码），peek 按偏移从只读案卷原位取原文、仅进 stdout 内存态。
- 修复 `eval --real` / `--real-manifest` / `--real-json-out` 从 CLI 顶层 parser 进不去的 parse bug（cli.py 的 eval 子命令补齐声明，与 evalkit 对齐）；新增 `eval --candidates / --candidate-peek / --candidate-finalize` 三个复核入口。默认脱敏链路逐字节不变。

## v1.0.102-20261114（r180 · 2026-11-14 07:07:17）

- 依赖安全自检加固（dep_audit）：新增 version.json `origin` 来源校验——按已知合法 PDFium 源构建标记（pdfium / sourcebuild / chromium / toolchained / pdfium-binaries）做启发式来源确认，结果进 `PdfiumStatus.provenance` / `provenance_ok`，仅诊断提示、不阻断主链路、不改变 CVE 判定。
- 关于页安全披露澄清「两套坐标系」：CVE 基线均为 PDFium build 号（chromium 坐标系），与 pypdfium2 版本号（如 5.15.2）属两套坐标系、不可直接比较；关于页头部状态行显式标注 build 号与来源，消除历史混淆。零 CVE 基线数字改动。

## v1.0.101-20261113（r178 · 2026-11-13 19:30:52）

- GUI 版 exe 补齐「短生命周期子进程分片」（直击大批量卡死根因）：此前只有 CLI 版走 batch_runner.run_sharded，GUI 版进程内跑 pipeline.run，拖大批量（如数千文件）会重演 native 内存累积退化（卡死/弹错零产出）；现 GUI 大批量（≥200 文件/目录）自动走分片，进程退出即归还 native 内存。
- 关键设计：GUI 是 windowed exe（子进程 stdout→devnull 会使看门狗/进度心跳失效），分片子进程强制改用同目录 console 兄弟 exe（不动脱敏_CLI.exe）；无该 exe 时自动退化为进程内处理。跨进程用 `md5(inputs)` 对齐子进程报告 `_batch_report_<md5>.json`（只记整数/路径，零原文），父编排器据此回收 replaced_total/ok_count/映射表。新增 ShardedReport 适配器，复用现有弹窗与进度条代码（零改动）。cancel 透传至看门狗与逐文件前置检查。
- CLI 侧 `_should_shard` 委托 batch_runner.should_shard 单源；config_json 子进程分支写回标量汇总。

## v1.0.100-20261113（r177 · 2026-11-13 22:01:17）

- 修复桌面版 1.0.99 实机崩溃：r176 新增的 `pptx_handler.py` 漏同步进分发目录，导致 `from .formats import pptx_handler` 在 `_dispatch` 顶层导入即 `ImportError`、整批零产出；并在 `formats/__init__.py` 末尾显式导出全部 handler，根治「漏同步即崩溃」隐患（缺失文件由桌面同步覆盖补全）。
- 脱敏日志文件每条加毫秒级墙钟时间戳（此前文件行完全无时间，只有显示端 `[耗时s]` 前缀，逐条追溯时间线困难）。
- GUI 复核 tab 改用 `QScrollArea` 包裹，窗口较矮时底部控件不再被截断（与脱敏 tab 一致）。

## v1.0.99-20261113（r176 · 2026-11-13 22:01:17）

- 复用重构与结构清理：抽 `redact/formats/_common.py` 承载 `ensure_dest_dir`/`local_name` 单源工具，10 个老 handler（docx/pptx/xlsx/image/ofd/ole/pdf/rtf/txt）统一改用，消除重复样板；`LengthMismatchError` 从 ooxml_text 迁入中性 `_common`（ooxml_text re-export 兼容）；EML 复用既有 `txt_handler.redact_text_in_memory` 纯文本脱敏核心；HTML `clean_metadata` 修正 `HTMLParser` 缺 encoding 导致的非 ASCII 双重编码。
- SVG / HTML 安全硬化（新增开关，默认关）：`RedactConfig.strip_active_content` 开启后剥离 `on*` 事件属性、`javascript:`/`vbscript:`/`data:text/html` 伪协议、以及资源型标签（img/image/iframe/link/script 等）的 HTTP(S)/FTP/相对协议外链资源属性；`<a>` 正常导航外链与 `data:` 内嵌图像不剥，默认关零产物变化。
- 格式覆盖补齐：OpenDocument（ODT/ODS/ODP）、HTML/HTM、EML 邮件、SVG、通用 XML 五项格式支持，复用 lxml + 标准库 + ZIP，零新增依赖；ODF/HTML 内嵌图片与 meta 作者清理，SVG/HTML 跳过 `<script>`/`<style>`，EML 邮件头与地址本地名掩码、MIME 结构保留。配套回归测试全过。
- 输出约定变更（文件夹产物镜像树逐段加 `_脱敏`）：文件夹模式产物落到源文件夹父目录 `<源文件夹名>_脱敏/`，**每个目录与文件**都加 `_脱敏` 后缀（根目录名已带后缀不变）；`pipeline.plan()` 镜像树逐段加后缀 + `batch_runner._canonical_dir_output` 沿祖先上爬对齐，源目录残留的上一轮产物（旧 `_脱敏` 目录、报告、映射表）自动跳过、不会二次脱敏。该行为随 v1.0.99 引入、现经 v1.0.101 分发（CLI/GUI 一致）。

## v1.0.98-20261113（r174+r175 · 2026-11-13 09:14:23）

- 格式覆盖补齐（r175）：DOCX 公式 OMML `m:t` 文本等长脱敏；OFD 内嵌图片（印章/证件照/扫描页）像素级涂黑；XLSX 内嵌图片脱敏；多页 TIFF 逐帧全帧脱敏；新增 RTF 富文本脱敏（复用 rich_text 控制字保留脱敏器，仅脱文本跑、保留结构）。配套回归测试全过。
- 修复跨进程/分片假名非确定性（r174）：确保同原文→同假名在分片与进程内路径一致（e2e digest 不变）。

## v1.0.97-20261113（r173 · 2026-11-13 09:14:23）

- 大批量短生命周期子进程分片（直击卡死根因）：新增 redact/batch_runner.py，对 ≥200 文件的大批量自动拆为「以目录为单元」的子进程（模型只加载一次后即退出，native 内存随进程归还操作系统），配进度心跳看门狗与目录级超时降级逐文件兜底；产物字节级与原进程内路径一致，纯 app/redact 改动、随补丁即时送达已发行 exe 的 CLI 侧。
- 修复两处分片缺陷：_process_file 的 --no-ocr 重试标志曾污染 -i 取值（触发 argparse 误判）、目录分片降级曾把目录路径误传给只处理文件的 _process_file；状态文件改为单一权威来源（files 记每文件结果、dirs 仅作重启跳过标记）。
- CLI 新增 --batch-shard / --no-batch-shard / --config-json 三个开关（大批量默认自动启用分片）。

## v1.0.96-20261113（r171 · 2026-11-13 01:39:14）

- EXE 批量卡死可观测性：新增 `redact/diagnostics.py`，经统一入口 `redact/cli.main()` 随补丁送达已发行 exe（三条入口 GUI/CLI/web 均经此入口）；faulthandler 全线程栈定时转储（默认 300s）到 `log/卡死堆栈.log`、windowed 下 stderr 从 devnull 重定向到 `log/诊断错误.log`，卡死时栈与报错不再被静默吞掉；`log/运行心跳.txt` 零原文记录 `done/total/phase` 进度点（文件名/原文均不落盘），外部看门狗可据此区分「卡住」与「跑完」；`RCS_DIAG=0` 完全关闭、`RCS_DIAG_DUMP_SEC` 调间隔，`atexit` 幂等清理。
- 推理期并发死锁防御（默认关显式开关，不擅改默认链路）：`redact/formats/ocr.py` 新增独立于 `_ENGINE_LOCK` 的 `_INFER_LOCK`，`RCS_SERIAL_OCR=1` 时把 `session.Run()` 串行化以防 3 路并发 OCR 触发 native barrier 死锁；实测开启后并发度 4→1、吞吐代价约 2.1× 耗时，故默认保持关闭、零产物变化。
- 顺带修复 r170 遗留的图片 OCR 文字版 `SidecarLeakError` NameError（导入被误移进内层函数致外层不可见，19 个图片用例全 FAIL，全量回归现 1660/0/0）。

## v1.0.95-20261112（r170 · 2026-11-13 01:39:14）

- Office 文档内嵌图片脱敏（H2）：docx 的 `word/media/*` 现接入图片 OCR 涂黑核心，照片/扫描图里的姓名、身份证号等被像素级脱敏；`.doc` 二进制图片经 `--use-com` 转换路径（.doc→docx→脱敏图片→转回 .doc）一并覆盖，不再「图片跳过」。
- OLE2（.doc/.wps）脱敏性能修复（H1）：不再把整文件当上千万字符文本丢给 NER；只把「含中文或长度≥8 的字母数字」连续段送识别，8~29MB 照片拼版文档从跑满 1200s 卡死降到秒级，等长替换不变量不变。
- 抽取图片脱敏内存核心 `_redact_image_obj`，独立图片文件 / docx 内嵌图片共用，独立图片 OCR 文字版逻辑不变。

## 早期版本（v1.0.1–v1.0.93）

基础能力在此区间累计完成：规则 + NER 双引擎（词典 / thulac / ONNX BERT 三种后端离线可用）、PDF 三模式（clean / raster / overlay 真清洗）、OCR 词级涂黑与质量门控、加密映射表（AES-256-GCM）与跨文件一致假名、脱敏后审计、交互式人工复核工作台、材料类型自动路由（27 类）、机器可读报告与集成契约、场景化隐名预设（casefile / public_doc）、PDF 取证级结构残留自检、多格式覆盖（Doc / PDF / OFD / XLSX / 图片 / RTF 等 18 种）、大批量卡死可观测性诊断。完整逐轮记录见项目迭代日志。
