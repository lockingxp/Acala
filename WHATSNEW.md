# 不动脱敏 —— 更新记录（What's New）

> 每版只记「改了什么」，一行一条；背景、根因与实测数据见项目迭代日志。
> 版本号规则：`1.0.<修订号>-<日期>`，修订号只增不减。

## v1.0.110-20261114（r198）

- 速度轮·批内匿名化一致性修复：`MappingStore.get_or_create` 的假名派生 seq 由「进程本地发现顺序计数器」改为按实体 sha256 确定性派生（`_stable_seq`），修复大批量跨分片同一真实人被打成两个不同假名、破坏批内匿名化一致性的问题，恢复 r174「分片不改脱敏结果」的字节级承诺；顺带补 split 路径端到端字节一致性集成测试（`test_r197_shard_split_equality`）抓出该缺陷；默认链路 e2e digest 因确定性 seq 刷新（属刻意合理变更，已复现稳定）。

## v1.0.109-20261114（r197）

- 大批量分片加尺寸维度：gating 新增 `batch_shard_size_mb`（默认 1024MB，体积超阈值也强制分片）；per-chunk 尺寸预算（默认 1GB，巨型目录沿 os.walk 切多片，单片内存有界 + 故障隔离）；CLI `--batch-shard-size-mb` 与 config.json 透传。

## v1.0.108-20261114（r196）

- 大批量自动分片阈值从硬常量 200 改为可配置：新增 `RedactConfig.batch_shard_threshold`（默认 100，较原 200 更保守，常见案卷目录几十~上百文件即享子进程内存安全）；CLI `--batch-shard-threshold N` 与 `config.json` 均可覆盖，`--no-batch-shard` 时本参数无效。GUI/CLI 共用同一判定单源（`batch_runner.should_shard`）；进程内与分片产物逐字节一致（分片路径字节级一致，r174）。零新增依赖、默认链路零变化。

## v1.0.107-20261114（r193）
- 速度轮：清理 `golden_real.evaluate_real` 恒真 `precision`/`f1` 计算与 `fp_checked` dead code；明确真实召回分类别受限精度口径指向 `per_type.detection_recall`，输出 schema 零变化。

## v1.0.106-20261114（r192）

- 落实 r189/r191 反复登记的复核交互健壮性（r190 已证数据完整性成立，此为体验收尾）：`--candidate-review` 交互式批量裁决遇到 **Ctrl-C（KeyboardInterrupt）/ stdin EOF（EOFError）** 时优雅收尾（打印「已中断、可断点续裁」、置 quit 返回），不再 traceback 逃逸到调用方；`peek` 单篇异常（如候选 sample 文档被移走）按可观测跳过（stderr/stdout 仅异常类型名、零原文零明细、计入 peek_failed/skipped、不中断整轮、不写决策），与 r185 detector 失败可观测哲学一致。决策仍逐条增量落盘零丢失、断点续裁不重不漏（r190 500 项压测回归 PASS）。默认脱敏链路零变化、完全离线、零新增依赖。
- 配套测试扩到 22 断言：EOF/Ctrl-C 优雅收尾、peek 异常可观测跳过且第 2 项仍裁决、零原文/明细；neg_fuzz 双回检 PERSON 误报 0。

## v1.0.105-20261114（r188）

- #369 复核链路补齐「好用」一环：新增 `eval --candidates <root> --candidate-review` 交互式批量裁决。逐个展示 masked+类型+出现次数+按偏移从只读案卷原位抽取的原文（原文仅进 stdout 运行时内存态、绝不落盘），人工 y/n/s/q 裁决 keep/discard/稍后/退出；决策增量写 `golden_decisions.jsonl`（仅 key+keep 零明文），支持断点续裁（已决策项跳过），未识别输入 fail-closed 按「稍后」不默认 keep。把 r184 打通的「extract→peek→finalize」从能用推到好用。完全离线、纯 CLI、零新增依赖，默认脱敏链路逐字节不变。
- 配套测试扩到 19 断言：review 全分支计数、决策零明文+原文仅 stdout、未识别输入不默认保留、断点续裁、CLI 双 parser 对齐；真实案卷 e2e 27 唯一值→裁决 5→续裁 already=5→源案卷零污染；neg_fuzz 双回检 PERSON 误报 0。

## v1.0.104-20261114（r185）

- 审计速度轮修真 bug：`golden_candidates.extract_candidates` 原 `except Exception: continue` **静默吞掉检测后端异常**（零记录零告警），若 NER 系统性失败会产出空/残缺候选清单却无任何信号，进而误导 `eval --real` 的真实召回结论——正对应项目历史教训「engine 曾吞 NER 后端 TypeError 而测试全绿」。改为可观测化：失败篇相对路径收集进 `failed_docs`，异常类型名进运行时 stderr（不落盘、不含原文/明细），单篇失败不中断整批的设计意图不变。
- fail-closed 加固：`run_extract` 返回 `detector_failed`/`complete`；`run_finalize` 检测到失败篇时**拒绝写残缺 `golden_manual.jsonl`**（`written=False`），CLI 相应分支返回非 0 并提示修复检测环境后重试，杜绝基于不完整 occurrence 下召回结论。默认脱敏链路零变化（跨版 digest 硬断言相等）。
- 配套新增 3 断言（共 14/14）：detector 异常被收集且其余篇仍出候选、`run_extract` 报 `complete=False`、`run_finalize` fail-closed 拒绝写 manual；neg_fuzz 双回检 PERSON 误报 0。

## v1.0.103-20261114（r184）

- 解阻塞 #369 黄金集人工复核「链路第一环断裂」：新增 `redact/golden_candidates.py`，提供「真实案卷 → 引擎初筛候选 → 按 (类型,sha256) 去重 → 零明文复核清单 → 人工裁决 → 回展全量 occurrence → `golden_manual.jsonl`」闭环，`eval --real` 可直接消费得真实召回。全程完全离线、清单/决策/manual 三处**零原文落盘**（只记偏移+短指纹+等长掩码），peek 按偏移从只读案卷原位取原文、仅进 stdout 内存态。
- 修复 `eval --real` / `--real-manifest` / `--real-json-out` 从 CLI 顶层 parser 进不去的 parse bug（cli.py 的 eval 子命令补齐声明，与 evalkit 对齐）；新增 `eval --candidates / --candidate-peek / --candidate-finalize` 三个复核入口。默认脱敏链路逐字节不变。
- 配套 `test_r184_golden_candidates`（11 断言）：去重/掩码/零明文落盘/路径防穿越/决策回展/与 `golden_real._load_manual` 对接/CLI parse 回归/完全离线；neg_fuzz 双回检 PERSON 误报 0；真实案卷 e2e 冒烟 12 篇→141 候选→27 唯一值→回展 15 条 manual，源案卷零污染。

## v1.0.102-20261114（r180）

- 依赖安全自检加固（dep_audit）：新增 version.json `origin` 来源校验——按已知合法 PDFium 源构建标记（pdfium / sourcebuild / chromium / toolchained / pdfium-binaries）做启发式来源确认，结果进 `PdfiumStatus.provenance` / `provenance_ok`，仅诊断提示、不阻断主链路、不改变 CVE 判定。
- 关于页安全披露澄清「两套坐标系」：CVE 基线均为 PDFium build 号（chromium 坐标系），与 pypdfium2 版本号（如 5.15.2）属两套坐标系、不可直接比较；关于页头部状态行显式标注 build 号与来源，消除历史多轮修正留下的混淆。零 CVE 基线数字改动。
- 配套 `test_r180_origin_provenance` 用例。

## v1.0.101-20261113（r178）

- GUI 版 exe 补齐「短生命周期子进程分片」（直击 r171 根因）：此前只有 CLI 版走 batch_runner.run_sharded，GUI 版进程内跑 pipeline.run，拖大批量（如数千文件）会重演 native 内存累积退化（卡死/弹错零产出）；现 GUI 大批量（≥200 文件/目录）自动走分片，进程退出即归还 native 内存。
- 关键设计：GUI 是 windowed exe（子进程 stdout→devnull 会使看门狗/进度心跳失效），分片子进程强制改用同目录 console 兄弟 exe（不动脱敏_CLI.exe）；无该 exe 时自动退化为进程内处理。跨进程用 `md5(inputs)` 对齐子进程报告 `_batch_report_<md5>.json`（只记整数/路径，零原文），父编排器据此回收 replaced_total/ok_count/映射表。新增 ShardedReport 适配器，复用现有弹窗与进度条代码（零改动）。cancel 透传至看门狗与逐文件前置检查。
- CLI 侧 `_should_shard` 委托 batch_runner.should_shard 单源；config_json 子进程分支写回标量汇总。

## v1.0.100-20261113（r177）

- 修复桌面版 1.0.99 实机崩溃：r176 新增的 `pptx_handler.py` 漏同步进分发目录，导致 `from .formats import pptx_handler` 在 `_dispatch` 顶层导入即 `ImportError`、整批零产出；并在 `formats/__init__.py` 末尾显式导出全部 handler，根治「漏同步即崩溃」隐患（缺失文件由桌面同步覆盖补全）。
- 脱敏日志文件每条加毫秒级墙钟时间戳（此前文件行完全无时间，只有显示端 `[耗时s]` 前缀，逐条追溯时间线困难）。
- GUI 复核 tab 改用 `QScrollArea` 包裹，窗口较矮时底部控件不再被截断（与脱敏 tab 一致）。

## v1.0.99-20261113（r176）

- 复用重构与结构清理：抽 `redact/formats/_common.py` 承载 `ensure_dest_dir`/`local_name` 单源工具，10 个老 handler（docx/pptx/xlsx/image/ofd/ole/pdf/rtf/txt）统一改用，消除重复样板；`LengthMismatchError` 从 ooxml_text 迁入中性 `_common`（ooxml_text re-export 兼容）；EML 复用既有 `txt_handler.redact_text_in_memory` 纯文本脱敏核心；HTML `clean_metadata` 修正 `HTMLParser` 缺 encoding 导致的非 ASCII 双重编码。
- SVG / HTML 安全硬化（新增开关，默认关）：`RedactConfig.strip_active_content` 开启后剥离 `on*` 事件属性、`javascript:`/`vbscript:`/`data:text/html` 伪协议、以及资源型标签（img/image/iframe/link/script 等）的 HTTP(S)/FTP/相对协议外链资源属性；`<a>` 正常导航外链与 `data:` 内嵌图像不剥，默认关零产物变化。
- 格式覆盖补齐（r176 代码此前已落地）：OpenDocument（ODT/ODS/ODP）、HTML/HTM、EML 邮件、SVG、通用 XML 五项格式支持，复用 lxml + 标准库 + ZIP，零新增依赖；ODF/HTML 内嵌图片与 meta 作者清理，SVG/HTML 跳过 `<script>`/`<style>`，EML 邮件头与地址本地名掩码、MIME 结构保留。配套回归测试全过。
- 输出约定变更（文件夹产物镜像树逐段加 `_脱敏`）：文件夹模式产物落到源文件夹父目录 `<源文件夹名>_脱敏/`，**每个目录与文件**都加 `_脱敏` 后缀（根目录名已带后缀不变）；`pipeline.plan()` 镜像树逐段加后缀 + `batch_runner._canonical_dir_output` 沿祖先上爬对齐，源目录残留的上一轮产物（旧 `_脱敏` 目录、报告、映射表）自动跳过、不会二次脱敏。该行为随 v1.0.99 引入、现经 v1.0.101 分发（CLI/GUI 一致）。

## v1.0.98-20261113（r174+r175）

- 格式覆盖补齐（r175）：DOCX 公式 OMML `m:t` 文本等长脱敏；OFD 内嵌图片（印章/证件照/扫描页）像素级涂黑；XLSX 内嵌图片脱敏；多页 TIFF 逐帧全帧脱敏；新增 RTF 富文本脱敏（复用 rich_text 控制字保留脱敏器，仅脱文本跑、保留结构）。配套回归测试全过。
- 压测门禁（r175 收尾）：大批量无泄漏/死锁验证（tests/soak_memory.py）通过。
- 审计速度轮（r174）：修复跨进程/分片假名非确定性，确保同原文→同假名在分片与进程内路径一致（e2e digest 不变）。

## v1.0.97-20261113（r173）

- 大批量短生命周期子进程分片（直击 r171 卡死根因）：新增 redact/batch_runner.py，对 ≥200 文件的大批量自动拆为「以目录为单元」的子进程（模型只加载一次后即退出，native 内存随进程归还操作系统），配进度心跳看门狗与目录级超时降级逐文件兜底；产物字节级与原进程内路径一致，纯 app/redact 改动、随补丁即时送达已发行 exe 的 CLI 侧。
- 修复两处分片缺陷：_process_file 的 --no-ocr 重试标志曾污染 -i 取值（触发 argparse 误判）、目录分片降级曾把目录路径误传给只处理文件的 _process_file；状态文件改为单一权威来源（files 记每文件结果、dirs 仅作重启跳过标记）。
- CLI 新增 --batch-shard / --no-batch-shard / --config-json 三个开关（大批量默认自动启用分片）。

## v1.0.96-20261113（r171）

- EXE 批量卡死可观测性（根因诊断复盘落地的零默认行为变化改进）：新增 `redact/diagnostics.py`，经统一入口 `redact/cli.main()` 随补丁送达已发行 exe（三条入口 GUI/CLI/web 均经此入口）；faulthandler 全线程栈定时转储（默认 300s）到 `log/卡死堆栈.log`、windowed 下 stderr 从 devnull 重定向到 `log/诊断错误.log`，卡死时栈与报错不再被静默吞掉；`log/运行心跳.txt` 零原文记录 `done/total/phase` 进度点（文件名/原文均不落盘），外部看门狗可据此区分「卡住」与「跑完」；`RCS_DIAG=0` 完全关闭、`RCS_DIAG_DUMP_SEC` 调间隔，`atexit` 幂等清理。
- 推理期并发死锁防御（默认关显式开关，不擅改默认链路）：`redact/formats/ocr.py` 新增独立于 `_ENGINE_LOCK` 的 `_INFER_LOCK`，`RCS_SERIAL_OCR=1` 时把 `session.Run()` 串行化以防 3 路并发 OCR 触发 native barrier 死锁；实测开启后并发度 4→1、吞吐代价约 2.1× 耗时，故默认保持关闭、零产物变化。
- 检测门禁：新增 `tests/soak_memory.py` 内存水位曲线断言（合成 N 文件采样进程 commit，后半段中位数不得高出前半段阈值，专抓累积型退化，负向自证可捕获注入式 6MB/采样泄漏），`tests/run.py` 第 68 节静态守护诊断契约/开关默认关/心跳零原文/锁默认不启用。
- 审查与文档：新增 `资料库对齐/可靠性审查清单.md`（长时程/大规模/native 资源生命周期/无异常阻塞/跨模块锁覆盖类别）；README 新增「大批量运行与可靠性」节（分批/CLI/`RCS_ORT_INTRA`/关浏览器/页文件运维建议与新诊断开关用法），并顺带修复 r170 遗留的图片 OCR 文字版 `SidecarLeakError` NameError（导入被误移进内层函数致外层不可见，19 个图片用例全 FAIL，全量回归现 1660/0/0）。

## v1.0.95-20261112（r170）

- Office 文档内嵌图片脱敏（H2）：docx 的 `word/media/*` 现接入图片 OCR 涂黑核心，照片/扫描图里的姓名、身份证号等被像素级脱敏；`.doc` 二进制图片经 `--use-com` 转换路径（.doc→docx→脱敏图片→转回 .doc）一并覆盖，不再「图片跳过」。
- OLE2（.doc/.wps）脱敏性能修复（H1）：不再把整文件当上千万字符文本丢给 NER；只把「含中文或长度≥8 的字母数字」连续段送识别，8~29MB 照片拼版文档从跑满 1200s 卡死降到秒级，等长替换不变量不变。
- 抽取图片脱敏内存核心 `_redact_image_obj`，独立图片文件 / docx 内嵌图片共用，独立图片 OCR 文字版逻辑不变。

## 早期版本（v1.0.1–v1.0.93）

基础能力在此区间累计完成：规则 + NER 双引擎（词典 / thulac / ONNX BERT 三种后端离线可用）、PDF 三模式（clean / raster / overlay 真清洗）、OCR 词级涂黑与质量门控、加密映射表（AES-256-GCM）与跨文件一致假名、脱敏后审计、交互式人工复核工作台、材料类型自动路由（27 类）、机器可读报告与集成契约、场景化隐名预设（casefile / public_doc）、PDF 取证级结构残留自检、多格式覆盖（Doc / PDF / OFD / XLSX / 图片 / RTF 等 18 种）、大批量卡死可观测性诊断（r171）。完整逐轮记录见项目迭代日志。
