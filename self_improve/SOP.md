# 自我迭代机制 SOP（闭环五步 · 可循环）

## 目的

用真实案卷驱动产品迭代，替代人工临时抽查。每轮从真实案卷随机抽样 → 脱敏 →
**独立子代理**分析噪声并判定根因 → 主代理复核改代码 → 全量测试。轮次循环往复，
每轮产物留痕可追溯。

## 五步闭环

```
① 抽样  -> ② 脱敏  -> ③ 独立审计  -> ④ 复核修复  -> ⑤ 测试
  ^                                                    |
  |_____________________ 下一轮 ________________________|
```

### ① 抽样（`sample_cases.py`）

- **语料源（2026-11-22 用户扩充，默认 all）**：
  - `case`：真实执法案卷 `./Desktop/案卷副本`（年度目录/案卷目录两级；2026-11-23 用户指定改用副本）
  - `web`：桌面「网络资料」`./Desktop/网络资料`——公开真实语料，
    含 人名数据 / 机构名录 / 地址数据 / 执法案卷 / 合同 / 常见脱敏对象分类 六类，
    按「一级分类/二级子目录」取样（纯 .md/.csv 文本，README 明确「真实完整未脱敏」）
  - `all`：两源合并（默认），每轮种子=轮次号，可复现
  - 命令：`--source case|web|all`（默认 all）
- 每批固定抽 **20 个目录**（不是散文件；2026-11-23 用户明令，从 r012 起每批 20），种子 = 轮次号，可复现。命令显式带 `--n 20`
- 排除：已在本轮之前抽过的目录（读 `runs/_sampled_history.json`）、照片子目录、
  已带 `_脱敏` 的输出目录；`索引`/元数据不取样
- 产物：`runs/rNNN/sampled.json`（目录路径 + 文件数 + 采样种子 + sha256 清单 + source 字段）

### ② 脱敏（`run_redact.py`）

- 调用 CLI：`python main.py redact -i <案卷> ... --write-mapping -p <密码> --json-report --no-ocr --skip-images --skip-pdf --skip-ofd`
- **规则层聚焦（用户 2026-11-19 口径）**：迭代只检验规则识别层，不跑 OCR、
  不处理图片/PDF/OFD（太慢且与规则噪声无关）；只让文本 / docx / xlsx 的
  文本层过引擎。每轮分钟级。
- **最高召回 NER 模式（2026-12-05 用户令，r786 起固定）**：迭代脱敏一律加 CLI
  `--ner max_recall`（jieba 先跑人名 + tagger 补 18 类 PII），暴露全类型识别噪声；
  产品默认 auto 不受影响。`run_redact.py` 已固化该档位。
- **全实体类型开关（2026-11-22 用户明令，默认开）**：迭代脱敏一律加 CLI `--all-entities`，
  把 DATE / AMOUNT / ACCOUNT / PROPERTY_CERT / COORD 及边缘证件等**产品默认关的类型全部打开**，
  让审计暴露全类型噪声。`run_redact.py` 默认 `--all-entities`，仅对照实验用 `--no-all-entities` 关。
  manifest 记 `all_entities` 字段。审计复核须区分「全开导致的案情要素过度脱敏」（设计使然，
  记 P2 说明、不驱动改码）与「真 bug 噪声」（驱动修复）；产品默认链路行为不受迭代影响。
- **性能护栏**：网络资料存在上千文件的巨型目录（如「信披与公司文件」），
  `run_redact.py` 单目录最多喂 `MAX_FILES_PER_CASE=30` 个文本文件（按文件名排序取前 30），
  保证每轮分钟级——这是采样口径，不追求全量覆盖该目录。
  r010（20 案卷大样本）补 `MAX_BYTES_PER_CASE=2MB` 总字节预算：文件数护栏
  挡不住「30 个 1MB 大文件」（曾跑 20 分钟无产出），按文件名排序累加超 2MB 即止。
  两个护栏都是采样口径，小文件案卷不受影响。
  r011：`sample_cases.py` 增加 `--min-files/--max-files` 规模过滤（抽样阶段就
  排除 77494 文件的巨无霸与 0 文件空目录），命令
  `sample_cases.py --round N --n 20 --min-files 3 --max-files 120`。
  大样本迭代推荐用此区间，双源取样（案卷/网络资料）保持代表性。
- 先把文本类文件镜像复制到 `runs/rNNN/staged/<案卷名>/`（CLI 无 --output，
  直接跑会写入源目录），再对副本跑——**源案卷全程只读**
- 输出到 `runs/rNNN/staged/<案卷名>/*_脱敏/`，映射表与 JSON 报告一并留存
- **零污染铁律**：源案卷只读，运行前后文件 sha256 一致（脚本自动校验）
- 产物：`runs/rNNN/manifest.json`（源/staged/产物/映射/报告路径 + 命令 + rc）

**性能边界（实测教训）**：整目录喂 CLI 时 `.doc` 二进制的写盘前 rescan 会全量
UTF-16LE 解码 + candidates 双遍扫描（每份数秒），10 案卷混合目录曾跑满 120s
超时。故工具链只挑文本类后缀、复制到 staged 后按文件喂，每轮稳定在 ~100s。
`.doc`/图片/PDF 的噪声不进规则层迭代（另有专门审计轮覆盖）。

### ③ 独立审计（`独立子代理`，由主代理派发）

- 主代理用 Agent 工具派 **general-purpose 子代理**，与实现者隔离（子代理不知道代码怎么改的）
- 输入：`runs/rNNN/sampled.json` + `manifest.json` + 脱敏产物路径 + 本报告模板
- 子代理任务：逐案卷比对源与产物，找**残留明文 / 过度脱敏 / 可读性崩塌 / 隐私泄漏**，
  判定根因分类（识别层 / 替换层 / 格式层 / 流程层），输出 `runs/rNNN/audit.json`
- 独立性保障：子代理只拿产物与源，**不看实现代码**，避免"为现有实现找理由"

### ④ 复核修复（主代理）

- 主代理逐条复核 audit.json：`确认 / 驳回（附理由）`，写入 `runs/rNNN/review.json`
- 确认项：定位代码 → 修复 → 补测试断言（每个根因必须有对应测试）
- 驳回项：记录为什么不是问题（避免下一轮重复报）

### ⑤ 测试（`verify.py`）

- 三关：全量 `tests/run.py` / 变异探针 / e2e digest。
- **fast 模式（2026-11-22 用户「减少全量回归」铁律）**：纯迭代工具链改动（产品代码零改）时跑
  `verify.py --round N --fast`（只跑 `--tier=fast` 快层 + 变异 + e2e，分钟级）；
  **凡涉及产品代码改动必须全量**（不带 --fast）。result.json 记 tier 字段。
- e2e digest 若变，检查是预期改动 → 更新基线（两次稳定）
- 变异探针 8/8 KILLED（9/0 当前）
- 通过后写 `runs/rNNN/result.json` + 追加云端迭代日志，轮次 +1

## 工具自身先验证（首轮实证）

- `verify.py` 首版用裸 `findall("SURVIVED")` 计数，把汇总行 "SURVIVED 0" 里的词
  也算成 1 个存活 → 门禁假 FAIL。已改为只数**行尾**判定词，先用单跑
  `tests/mutation_probe.py` 对照 9K/0S 验证解析后再接入门禁。
- 独立子代理也会误判：首轮把「校验位通过的 18 位号」当残留，复核发现产物与源
  号集合交集为 0（全是 r365 合法假证）。**判残留必须比对源∩产物集合**。
- 结论：每轮④复核不可省；工具与审计结论都要先自证，再驱动改代码。

## 硬约束（不可回退）

1. **真实案卷零污染**：源只读，sha256 前后校验；脱敏产物只在 `runs/` 内
2. **零明文落盘**：审计 JSON 只记 `类型 + 短指纹 + 相对路径`，不记完整敏感原文；
   子代理需要看原文时只能 stdout 输出，不写文件
3. **完全离线**：工具链零联网调用（子代理只做本地文件分析）
4. **中文输出**：所有报告与日志中文
5. **后台优先**：能后台跑的一律后台（`run_in_background`），主代理只在必要时介入

## 运行命令

```bash
cd desensitizer
.venv/Scripts/python self_improve/sample_cases.py --round 4                  # ① 抽样（默认 all 双源；可 --source web 只抽网络资料）
.venv/Scripts/python self_improve/run_redact.py --round 4                   # ② 脱敏（默认 --all-entities 全类型开）
# ③ 由主代理派子代理，提示词见 self_improve/agent_prompt.md
.venv/Scripts/python self_improve/verify.py --round 4                       # ⑤ 测试
```

## 产物目录

```
self_improve/runs/rNNN/
  sampled.json      # 抽样清单（可复现）
  manifest.json     # 脱敏产物清单
  audit.json        # 独立子代理噪声分析
  review.json       # 主代理复核结论
  result.json       # 测试结果与轮次结论
  output/           # 脱敏产物（含映射表/报告）
```

---

## 机器信号预检层（r784 合并 协作机 SOP，2026-12-05）

> 取长补短：协作机的「每轮抽样脱敏评估」提供**机器可判定**的质量信号，
> 本机五步闭环的**独立子代理审计**覆盖机器判不了的维度（过度脱敏/可读性）。
> 两层互补：先机器预检，再子代理深审。

### 产物残留自检五态（机器可判定）

| 信号 | 含义 | 驱动动作 |
|---|---|---|
| audit_pass | 产物无原文残留 | — |
| audit_residual | 高置信残留（长键或假名不在） | fix_residual：修识别/替换链路 |
| audit_suspect | 低置信命中（假名同在，疑似结构词保留） | 观察计数，不驱动修复 |
| audit_error | 产物文本抽取失败 | 修格式处理 |
| audit_no_text | 无文本层（光栅化/扫描件） | 设计行为，不计失败 |

**质量失败与容量失败分离**：超时（timeout=True）的 failed 不计入质量信号。

### 残留键画像落盘（r684，协作机 12-05 用户令）

轮 JSON 的 `cases[].residual_profile` 直接落盘残留/疑似批次的键画像，
**免二次诊断复跑**：

- 触发：批次 `audit_residual + audit_suspect > 0` 时，进程内重跑管线
  （临时目录、固定诊断密码、用完即清）。
- 画像口径（**零明文**）：每个残留键仅记 `type`（实体类型）、`len`（长度）、
  `masked`（首字+星号+尾字），原文绝不落盘。
- 直接分析：读轮 JSON 即可统计类型/长度分布定位修复面，无需复跑。

### 依赖守卫（r633 教训，协作机）

`sampled_noise_eval.py` 启动先跑 `_dep_guard.ensure_deps()`——WorkBuddy
应用更新会重置 python 环境（site-packages 是 junction，应用侧事件会干净
替换、已装依赖全部失效），缺失即自动 pip 补齐（评估链必须完整）。

### 双机 SOP 版本化

噪声迭代 SOP（`工程工具链/噪声迭代SOP.md`）为双机共用口径单一信源，
随工具链包版本化；本文件（self_improve/SOP.md）为本机五步闭环权威。
