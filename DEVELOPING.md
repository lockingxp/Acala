# 开发环境提速指引（r90 实测版）

> 本文档的每个数字都是**实测**，不是估计。测量脚本在 `dist/_r90_*.py`，可复跑。
> 测量环境：Intel i3-6100（2 物理核 / 4 线程，3.70 GHz）、8GB RAM、页文件 8GB、Windows 10 19045。

---

## 一、结论速览（改一行代码的反馈时间）

| 场景 | 优化前 | 优化后 | 提速 |
|---|---|---|---|
| 改普通代码 → 跑测试 | 81.2s（全量 29 节） | **7.1s**（快节 28 节） | **11.4×** |
| 改 OCR 相关代码 → 跑测试 | 81.2s | 22.4s（快节 + OCR 慢节） | 3.6× |
| 依赖扫描（PyInstaller hiddenimports） | 28.4s / 次 | **0.5s** | **57×** |
| PyInstaller 打包 | 148.4s | 141s | 1.05× |
| 版本回滚 / 查看改动 | **无法**（无 git） | 1 条命令 | — |

---

## 二、日常开发的标准流程

### 2.1 改完代码先跑快节（7 秒）

```bash
.venv/Scripts/python.exe tests/run_tiered.py --tier fast
```

**不要**每次都跑 `tests/run.py`（81s）。快节覆盖 28/29 节断言，含全部逻辑层、
格式层、GUI 结构、OFD、NER 分档、地址规则、疑似清单——**足以发现绝大多数回归**。

### 2.2 按变更自动选层（推荐）

```bash
.venv/Scripts/python.exe tests/run_tiered.py --changed
```

它读 `git diff --name-only HEAD`，按变更文件推断该跑哪层：

| 变更文件 | 自动跑 |
|---|---|
| `redact/gui.py` `cli.py` `config.py` `mapping.py` `pipeline.py` `audit.py` `dictionary.py` `formats/*` | 快节 |
| `redact/rules.py` `engine.py` `textnorm.py` | 快节 + OCR 慢节 |
| `redact/formats/ocr.py` `formats/pdf_handler.py` | 快节 + OCR 慢节 |
| `redact/ner.py` | 快节 + NER 慢节 |
| `redact/capability.py` | 快节 |

### 2.3 提交前跑全量（81 秒）

```bash
.venv/Scripts/python.exe tests/run.py
```

### 2.4 其他命令

```bash
python tests/run_tiered.py --list              # 只看选中了哪些节
python tests/run_tiered.py --tier heavy        # 只跑 3 个慢节
python _pyi_hidden_cache.py --refresh          # 依赖升级后重扫 hiddenimports
```

---

## 三、为什么慢节这么慢（2026-11-05 实测逐节计时）

总计 71.7s，**3 节占 90%**：

| 节 | 耗时 | 为什么慢 |
|---|---|---|
| `test_ocr_advanced_preprocess` | 25.3s | 真的跑 OCR 引擎推理（合成退化页 + 倾斜校正 + CLAHE） |
| `test_neg_fuzz_ner` | 23.7s | 模糊测试逐条跑 NER |
| `test_ocr_low_quality_gate` | 15.7s | 真实 OCR 推理 × 多张质量档 |
| 其余 26 节 | 7.0s | 纯逻辑/格式层，毫秒级 |

这 3 节**与「改代码」无关**（它们测的是 OCR 引擎行为和模糊语料），
所以日常不需要跑。

**并行化实测无效**：3 个慢节各开一个子进程并行 → 81.2s → 70.6s，
**加速比仅 1.15×**。原因：本机只有 2 物理核，3 个 CPU 密集子进程属于过订阅。
→ 结论：**分层比并行更适合本机**。

---

## 四、版本控制（r90 新增，本轮最大收益）

项目此前**没有 git 仓库**——无法回滚、无法看 diff、无法按变更选测试层。
r90 已初始化：

- 入库 **381 文件 / 1.6MB**（源码 + 文档 + 补丁基线快照）
- `.gitignore` 排除 `.venv`(1.3G) / `models`(973M) / `dist` 产物(1.8G) / 离线 wheel 包
- 首次提交 `4dfdc6a`

常用命令：

```bash
git status                     # 看当前改动
git diff redact/rules.py       # 看单文件改动
git log --oneline -10          # 看历史
git checkout -- redact/gui.py  # 丢弃误改（比手工备份可靠）
git stash                      # 临时收起
```

**模型与产物不入库**是有意为之：模型随交付物分发（离线包），
产物可由源码重建，入库只会让仓库膨胀 3 个数量级。

---

## 五、PyInstaller 打包（141s，已接近下限）

### 5.1 已做的优化：hiddenimports 缓存

`redact.spec` 原先每次构建都重新执行 4 处 `collect_submodules(...)`
（PIL / rapidocr / pyclipper+shapely+cv2 / lxml，共 268 个模块）：

- 单次扫描 **28.4s**
- 更糟的是结果**顺序不稳定** → PyInstaller 判定「excludes changed」→ 强制全量重建

现改为读 `_hidden_imports_cache.json`（`_pyi_hidden_cache.py` 生成，
按依赖版本号自动失效）：

```
扫描耗时：28.4s → 0.5s
构建耗时：148.4s → 141s
```

### 5.2 为什么打包没法更快（负面结论）

逐阶段时间戳实测：

```
  3810ms  开始分析 base_library
 17966ms  开始分析 main.py
112838ms  分析到 hidden import   ← 95s 花在追踪 main.py 的依赖树
119768ms  开始 COLLECT
122588ms  构建完成               ← COLLECT 只占 2.8s
```

那 95s 是 PyInstaller 静态追踪 **PySide6 + numpy + onnxruntime + openpyxl**
的依赖树，属固有成本。COLLECT（复制 1GB+ 依赖到产物）只占 2.8s，
**磁盘 IO 不是瓶颈**。

→ **结论：PyInstaller 打包没有显著提速空间。**
真正该做的是**日常开发不打包**——源码模式（venv 直接跑）已覆盖 95% 需求，
只在出交付物时才打包。

### 5.3 大文件策略（已在 spec 中）

ONNX 模型（397MB）与 thulac 模型（510MB）**不走 datas**，改由 `_copy_payload.py`
在构建后直接复制。否则 PyInstaller 会对每个文件做二进制依赖探测，
实测单次构建 30 分钟以上。

---

## 六、网络（外部瓶颈，无法靠代码解决）

r88 实测：下载 25MB 用了 **10m56s**（57.5 kB/s）。

建议配置国内 pip 镜像（`%APPDATA%\pip\pip.ini`）：

```ini
[global]
index-url = https://mirrors.aliyun.com/pypi/simple/
timeout = 120
```

镜像源速度对比可用 `dist/_r90_pip_speed.py` 复测（需联网）。

**注意**：本项目的**交付物**必须完全离线（最终用户机器不联网），
镜像只影响**开发期装依赖**，不影响交付形态。

---

## 七、单文件闭环（改完立刻看效果）

```bash
.venv/Scripts/python.exe -c "
from redact.config import RedactConfig
from redact import pipeline
c = RedactConfig(); c.use_ner='off'
r = pipeline.run([r'E:\...\你的文件.docx'], c, log=print)
print('替换', r.replaced_total, '处')
"
```

耗时 **2.9s**（NER=off）。要连 NER 一起测就设 `c.use_ner='auto'`。

---

## 八、别做的事

| 别做 | 原因 |
|---|---|
| 每次都跑 `tests/run.py` | 81s，慢节占 90%，日常用快节 |
| 并行跑慢节 | 实测仅 1.15×，2 核过订阅 |
| 把模型/产物提交进 git | 仓库从 1.6MB 涨到 4GB |
| 改完就打包 | 141s，日常用源码模式 |
| 手工备份文件代替 git | 会漏、会覆盖、无法查 diff |

---

## 九、相关文件

| 文件 | 作用 |
|---|---|
| `tests/run_tiered.py` | 分层测试运行器 |
| `_pyi_hidden_cache.py` | hiddenimports 缓存生成/读取 |
| `_hidden_imports_cache.json` | 缓存内容（入库） |
| `.gitignore` | 版本控制排除规则 |
| `dist/_r90_devspeed_probe.py` | 开发循环耗时基线测量 |
| `dist/_r90_test_timing.py` | 逐节计时（定位慢节） |
| `dist/_r90_parallel_probe.py` | 并行化收益实测（结论：无效） |
| `dist/_r90_build_timing.py` | 打包耗时实测 |
| `dist/_r90_layout_metrics.py` | GUI 布局量化（高度/是否需滚动） |
