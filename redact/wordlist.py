"""强制脱敏词库（黑名单）：本地纯文本词表的加载与匹配（r107）。

与 r93「默认不生成可还原凭据」零冲突：词库是用户事前指定的「必脱」约束，
不落盘映射表也能生效（跨批次、跨会话），与 r104 人工补录（事后纠错、
依赖映射表）互补。

  * 词库为 UTF-8 纯文本，每行一个词；``#`` 开头为注释，空行忽略。
  * GUI/WebGUI 也可直接传词表（表单），不依赖文件。
  * 匹配按原样（区分大小写与全角/半角），与识别同精度——字符间允许
    0~1 个分隔符（空白/连字符），不跨行。
  * 去分隔符后不足 ``MIN_WORD_LEN`` 字符的词在加载时丢弃（单字误伤面
    过大）；按归一化键去重；词数上限 ``MAX_WORDS``（正则交替编译与
    单次扫描的性能卫生，非业务限制）。
  * 完全离线：词库只可能来自本地文件或本机表单，无任何联网调用。
  * 默认不随程序提供词库文件——文件不存在即空词表，引擎行为零变化
    （r104/r105 默认链路逐字节不变红线的延续）。

命中语义（引擎 find() 内实现，与本模块的匹配能力分开）：
  * 填缝隙——与任一已识别/补录 span 位置重叠的出现一律跳过（该区域
    已被整体替换）；
  * 优先于白名单——用户明确要求必脱的词不再享受白名单豁免；
  * 不参与仲裁——词库命中只补不抢，绝不动识别器产出的区间。
"""

from __future__ import annotations

import os
import re
import sys
from typing import Iterable, List, Optional, Sequence

BLACKLIST_FILENAME = "强制脱敏词库.txt"
# r109：白名单与黑名单风格统一——同为本地纯文本词库文件，GUI 均为按钮 +
# 对话框编辑（此前白名单是逗号分隔文本框）。命名与「强制脱敏」对仗。
WHITELIST_FILENAME = "豁免词库.txt"

# r109：GUI 对话框在用户词库文件不存在时预填的**注释示例**——全部是 #
# 开头的注释，prepare/parse_lines 都会剥离 → 生效词为 0，默认零行为红线
# 延续；真实案卷实测默认链路无高频敏感漏脱（唯一滑脱是案卷专属简称，
# 跨案不通用），故默认词库只给示例不给生效词（用户拍板口径）。
EXAMPLE_TEXT = (
    "# 强制脱敏词库（黑名单）：每行一个词，# 开头为注释，空行忽略。\n"
    "# 命中按原样匹配（区分大小写与全/半角），字间允许 0~1 个空白/连字符；\n"
    "# 去分隔符后不足 2 字的词自动忽略。\n"
    "# 命中只补不抢（与已识别区间重叠按已替换处理），且优先于白名单豁免。\n"
    "# 下面是示例（删掉行首 # 才生效），换成你自己案子里的简称 / 代号：\n"
    "# 综合服务站\n"
    "# 二号库房\n"
)

# 去分隔符后少于此长度的词不生效：单字/单字母误伤面过大。
MIN_WORD_LEN = 2

# 生效词上限：单个正则交替的模式数与单次扫描成本都随词数线性增长，
# 5000 词已远超「一案一词库」的实际规模；超出部分在 prepare 阶段截断。
MAX_WORDS = 5000


def default_path(name: str = BLACKLIST_FILENAME) -> str:
    """词库默认位置：打包后在 exe 同级目录，源码运行时为当前目录。

    exe 目录是目录版工具的用户数据自然落点；源码开发运行时用当前目录，
    词库文件只有在用户通过 GUI 保存时才会创建，不会主动污染工程目录。
    r109：name 参数让白名单（豁免词库.txt）与黑名单共用同一落点逻辑。
    """
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.getcwd()
    return os.path.join(base, name)


def example_text() -> str:
    """黑名单对话框的注释示例文本（r109）：全注释、零生效词。"""
    return EXAMPLE_TEXT


def parse_lines(lines: Iterable[str]) -> List[str]:
    """解析多行文本（词库文件 / GUI 多行输入框 / WebGUI textarea 共用）。

    去首尾空白；``#`` 开头视为注释跳过；空行忽略。不改动词的大小写与
    全半角——匹配按原样，归一化只用于去重与映射键。
    """
    out: List[str] = []
    for line in lines:
        word = line.strip()
        if not word or word.startswith("#"):
            continue
        out.append(word)
    return out


def prepare(words: Iterable[str]) -> List[str]:
    """词表清洗：注释丢弃、过短丢弃、按归一化键去重（保留首次写法）、上限截断。

    返回的是**原形式**词表（大小写/全半角保持用户写法），供匹配使用；
    归一化键只用于判重（与映射表键同一口径：去分隔符 + 全角转半角 + 大写）。

    ``#`` 开头的词一律丢弃——注释剥离下沉到本函数后，词库文件 / GUI
    对话框 / WebGUI 表单 / CLI 参数四个入口语义统一（r107：表单按换行
    拆词后直接走 prepare，不再依赖调用方先剥注释）。
    """
    from .textnorm import normalize_for_key, strip_separators

    seen = set()
    out: List[str] = []
    for word in words:
        if not word:
            continue
        word = word.strip()
        if not word or word.startswith("#"):
            continue
        if len(strip_separators(word)) < MIN_WORD_LEN:
            continue
        key = normalize_for_key(word)
        if key in seen:
            continue
        seen.add(key)
        out.append(word)
        if len(out) >= MAX_WORDS:
            break
    return out


def load(path: str) -> List[str]:
    """读取词库文件并清洗。文件不存在或不可读时返回空表（不抛异常）。

    读取错误（如目录版 exe 目录只读）对脱敏流程是「无词库」而非失败；
    GUI/CLI 的调用方若需要让错误可见，应自行捕获 OSError 再调用本函数。
    """
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return prepare(parse_lines(fh))
    except OSError:
        return []


def build_pattern(words: Sequence[str]) -> Optional["re.Pattern"]:
    """把词表编成**单个**交替正则：一次 finditer 覆盖全部词。

    每个词按字符 ``re.escape`` 后用 0~1 分隔符类（rules.G）连接——与
    识别层同精度；词按长度降序排列，同起点处长词优先（Python re 交替
    是先到先得，必须把「张三」排在「张三丰」之后，否则短词先吃掉前缀）。
    空词表返回 None（引擎据此完全跳过扫描）。
    """
    if not words:
        return None
    from .rules import G  # 0~1 分隔符类，与 build_loose_pattern(loose=False) 同口径
    from .textnorm import is_blank

    parts: List[str] = []
    for word in sorted(words, key=len, reverse=True):
        esc = [re.escape(ch) for ch in word if not is_blank(ch)]
        if esc:
            parts.append(G.join(esc))
    if not parts:
        return None
    return re.compile("|".join(parts))
