"""
OCR 封装（可选组件）。

只依赖 rapidocr-onnxruntime + onnxruntime（Apache-2.0 / MIT），
不依赖 PaddlePaddle，不需要联网推理，模型首次使用按需下载。
没有装也能正常跑主流程 —— 扫描件与图片会自动跳过并在报告里说明。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

import os
import re
import threading

import math

import numpy as np

# 进阶预处理（r75）用到 cv2；缺 cv2 时整块安全降级（OCR 容错优先）。
try:
    import cv2
except Exception:
    cv2 = None

_ENGINE = None
_ENGINE_FAILED = False
# r86：失败原因与可重试标记。
#   · 原实现只有一个 _ENGINE_FAILED 布尔量，任何失败都被永久钉死，
#     且错误信息一律说「未安装 rapidocr-onnxruntime」——实测在**系统
#     提交内存被占满**时（commit 已提交 10.3GB / 限 11.9GB），onnxruntime
#     加载 OCR 模型会 bad allocation，此时组件明明装了，却报「未安装」，
#     用户会去白折腾 pip install。
#   · 现在区分两类失败：组件缺失（钉死，重试无用）与资源不足（内存/
#     分配失败，属瞬时环境故障，关闭占内存的程序后可能成功 → 允许有限
#     次重试）。
_ENGINE_FAIL_REASON = ""
_ENGINE_RETRYABLE = False
_ENGINE_RETRY_COUNT = 0
_MAX_INIT_RETRY = 2
# r85：引擎懒加载的并发守卫。无锁时多个 OCR 线程（文件级并行 +
# PDF 页级并行）会同时首发 get_engine，并发构造多个 RapidOCR →
# onnxruntime session 初始化冲突（bad allocation / Load model failed），
# 失败还会被 _ENGINE_FAILED 永久钉死。双重检查锁后全程只构造一次，
# 单线程行为零变化（无竞争时锁开销为零）。
_ENGINE_LOCK = threading.Lock()

# r171：推理期并发守卫（C1）。_ENGINE_LOCK 只保护**初始化**，不保护
# session.Run()。文件级并行 + PDF 页级并行叠加时，多个线程会并发调用同一
# onnxruntime InferenceSession；4 核上线程池超订时 OpenMP/ORT 的 barrier
# 等待可能永不满足，表现为「不崩、不抛异常、不前进」的静默挂起。
# 默认**关闭**（RCS_SERIAL_OCR=1 才启用）：加锁会让并发 OCR 推理串行化，
# 必然降低吞吐，不得在未经 AB/BA 实测与用户确认前改变默认链路。
# 引擎初始化刻意留在锁外，避免 _INFER_LOCK → _ENGINE_LOCK 双锁嵌套。
_INFER_LOCK = threading.RLock()
_SERIAL_OCR = os.environ.get("RCS_SERIAL_OCR", "").strip().lower() in {
    "1", "true", "yes", "on"
}


def set_serial_infer(enabled: bool) -> None:
    """运行期切换推理串行化（供测试 / 运维显式调整；不写回环境变量）。"""
    global _SERIAL_OCR
    _SERIAL_OCR = bool(enabled)


def serial_infer_enabled() -> bool:
    """返回当前推理串行化开关状态（默认 False）。"""
    return _SERIAL_OCR


# r87：因资源不足（内存）而**降级识别**的图片计数。降级 = 用更小分辨率
# 识别，小字可能漏识；实测在提交额度仅 1GB 的环境里会少识别 7~8 处而
# 流程「看起来成功」。报告据此显式提示，避免静默漏脱。
_DEGRADED_FRAMES = 0

# r63：rec_batch_num，文字识别器的推理切块大小。
# 实测 batch=4 最快（2.66s vs 默认 6 的 3.09s = -14%，69 框/图），
# 组批大小只影响推理速度，不改变识别输出（rec 输出顺序不变、文本相同）。
# 0 或 None 表示不覆盖，走 rapidocr 默认。
# RCS_RECBATCH 环境变量可临时覆盖（调试用）。
try:
    _REC_BATCH_NUM = int(os.getenv("RCS_RECBATCH", "4"))
except Exception:
    _REC_BATCH_NUM = 4

# 低质量 OCR 门控（r73：防止「糊扫描/反白/暗底」页面被静默漏脱）。
# 一个页面能识别出的词级框数低于该值时，说明 OCR 基本未提取到文本；
# 此时若没有命中敏感信息，该页不能当作「干净」页处理——而是需要人工复核，
# 否则用户会误以为扫描件已脱敏。
# 基线：真实照片页 47-50 框，合成 PII 页 clean 12 框，重度降质 4 框。
MIN_OCR_BOXES = 8


# 页面 OCR 词级框数是否低于质量门控。
def _is_low_quality_box_count(count: int) -> bool:
    return count < MIN_OCR_BOXES


# OCR 前图像增强开关（r56：借鉴商业脱敏产品的 OCR 预处理实践——
# 低分辨率与偏灰扫描件是识别率杀手；rapidocr 内部预处理不解决
# 尺寸问题）。保守设计：只在「明显低质量」时干预，其余原样放行，
# 避免rapidocr 已能处理的正常图像被外部处理反而劣化。
ENHANCE_OCR_IMAGE = True
_ENLARGE_MIN_SIDE = 800   # 短边低于此值才放大（300DPI 扫描件通常远超）
_ENLARGE_MAX_SCALE = 3.0  # 放大上限，避免对小图暴力放大产生锯齿噪声
# 仅当灰度 p2~p98 动态范围不足此值才做 autocontrast——
# 端点像素稀少但色阶已铺满的正常图（cutoff 会误裁这类端点）不被改动。
_CONTRAST_MIN_SPAN = 220

# r79：大图 OCR 像素预算（8GB 内存机器）
# 200DPI 下大页面可渲染到 4400x3300 以上，onnxruntime 的 det 模型会在
# Add 节点抛 bad allocation（张量分配失败）；异常被上层兜底成「0 框」，
# 干净页上的敏感串就会被漏脱。按实测把送入引擎的图限制在
# 最长边 <= 3200 且总像素 <= 8M（3200x2400 仍可正常识别），
# 推理后把框坐标按 1/scale 还原到原图，涂黑位置不变。
MAX_OCR_SIDE = 3200
MAX_OCR_PIXELS = 8_000_000


def _enhance_image(image):
    """OCR 前保守增强：短边过小→放大，色阶偏灰→autocontrast。

    输入是 rapidocr 接受的 BGR ndarray；处理后原样返回 ndarray。
    任何一步失败都安全降级为原图（OCR 容错优先）。
    """
    if not isinstance(image, np.ndarray) or image.size == 0:
        return image
    try:
        from PIL import Image, ImageOps

        # BGR -> RGB -> PIL
        src = image[:, :, ::-1] if image.ndim == 3 and image.shape[2] == 3 else image
        img = Image.fromarray(src)
        changed = False

        # 1) 低分辨率放大（识别率对小图最敏感）
        w, h = img.size
        side = min(w, h)
        if side < _ENLARGE_MIN_SIDE:
            scale = min(_ENLARGE_MIN_SIDE / side, _ENLARGE_MAX_SCALE)
            if scale > 1.05:
                img = img.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.LANCZOS,
                )
                changed = True

        # 2) 仅当灰度动态范围显著不足时才做对比度归一（偏灰扫描件）
        if img.mode in ("RGB", "L"):
            gray = np.asarray(img.convert("L") if img.mode == "RGB" else img)
            lo, hi = np.percentile(gray, [2, 98])
            if hi - lo < _CONTRAST_MIN_SPAN:
                img = ImageOps.autocontrast(img, cutoff=1)
                changed = True

        if not changed:
            return image
        out = np.asarray(img)
        # RGB -> BGR
        if out.ndim == 3 and out.shape[2] == 3:
            out = out[:, :, ::-1].copy()
        return out
    except Exception:
        return image


# ---------------------------------------------------------------------------
# 进阶 OCR 预处理（r75：倾斜校正 + 对比度增强 + 去噪）。
#
# 设计原则（沿用 r56 的保守哲学，避免把 rapidocr 已能处理的正常图改坏）：
#   · 全部按「质量检测」门控——干净页检测不到退化就原样放行；
#   · 全程保持灰度（CNN 类 OCR 比纯二值更吃灰度），不输出黑白二值图；
#   · 纯确定性（无随机），同一输入恒得同一输出，保证并行==串行像素一致；
#   · 任一子步骤抛异常都安全降级为原图（OCR 容错优先）。
# 目标场景：真实案卷里的「扫描版 PDF / 手机翻拍」常有 3~12° 倾斜、光照不匀、
# 椒盐噪点——这些恰好是 OCR 召回杀手（研究结论：歪斜 >5° 识别率明显下滑）。
# ---------------------------------------------------------------------------
ADVANCED_PREPROCESS = True
_DESKEW_MIN_ANGLE = 1.0     # 倾斜角绝对值小于此值不校正（避免亚像素抖动）
_DESKEW_MAX_ANGLE = 12.0    # 超过此极端角不校正（更像表格/图片而非文字歪斜）
_CLAHE_MIN_SPAN = 180       # 灰度 p2~p98 动态范围低于此值才做 CLAHE 增强
_DENOISE_NOISE_THR = 12.0   # 灰度与中值滤波差均值高于此值才去噪
_DESKEW_INK_MIN = 0.005     # 墨迹像素占比下限（低于=近乎空白/纯图，跳过校正）
_DESKEW_INK_MAX = 0.80      # 墨迹像素占比上限（高于=满屏黑/反白，跳过校正）


def _to_gray(image):
    if image.ndim == 3 and image.shape[2] == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return np.asarray(image)


def _text_ink_ratio(bw):
    """二值图（文字=255）里的墨迹占比，用于判断是否为可校正的文字页。"""
    total = float(bw.size)
    if total <= 0:
        return 0.0
    return float(np.count_nonzero(bw)) / total


def _estimate_skew_angle(gray):
    """投影剖面法估计文字行倾斜角（度，逆时针为正）。

    文字水平时行投影（各行的墨迹量）方差最大——文字行满墨、空行零墨形成
    强对比；倾斜会让行与行互相渗透、方差下降。扫描候选角求方差最大者。
    为速度，先在缩略图上粗扫再返回对应角（角度精度 0.5° 足够）。
    """
    h, w = gray.shape[:2]
    scale = max(1, min(w, h) // 400)
    if scale > 1:
        small = gray[::scale, ::scale]
    else:
        small = gray
    sh, sw = small.shape[:2]
    if sh < 8 or sw < 8:
        return 0.0
    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # 非文字页（墨迹占比异常）直接不校正
    if not (_DESKEW_INK_MIN <= _text_ink_ratio(bw) <= _DESKEW_INK_MAX):
        return 0.0
    cx, cy = sw / 2.0, sh / 2.0
    best_angle, best_score = 0.0, -1.0
    for ang in range(-int(_DESKEW_MAX_ANGLE * 2), int(_DESKEW_MAX_ANGLE * 2) + 1):
        a = ang / 2.0
        M = cv2.getRotationMatrix2D((cx, cy), a, 1.0)
        rot = cv2.warpAffine(bw, M, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        score = float(np.var(rot.sum(axis=1)))  # 行投影方差
        if score > best_score:
            best_score, best_angle = score, a
    return best_angle


def _deskew(gray):
    ang = _estimate_skew_angle(gray)
    if abs(ang) < _DESKEW_MIN_ANGLE or abs(ang) > _DESKEW_MAX_ANGLE:
        return gray
    h, w = gray.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), ang, 1.0)
    # 白底补边，避免裁掉角落文字
    return cv2.warpAffine(gray, M, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)


def _need_clahe(gray):
    lo, hi = np.percentile(gray, [2, 98])
    return (hi - lo) < _CLAHE_MIN_SPAN


def _need_denoise(gray):
    med = cv2.medianBlur(gray, 3)
    return float(np.mean(np.abs(gray.astype(int) - med.astype(int)))) > _DENOISE_NOISE_THR


def _advanced_preprocess(image):
    """r75 进阶预处理：倾斜校正 → 对比度增强 → 去噪（全部按检测门控）。

    输入/输出均为 rapidocr 接受的 BGR ndarray。关键不变量：**三步都未触发时
    原样返回输入**（不做任何灰度往返），保证干净页零改动、零损害。
    """
    if cv2 is None or not ADVANCED_PREPROCESS or not isinstance(image, np.ndarray) or image.size == 0:
        return image
    try:
        gray = _to_gray(image)
        changed = False
        ang = _estimate_skew_angle(gray)
        if _DESKEW_MIN_ANGLE <= abs(ang) <= _DESKEW_MAX_ANGLE:
            h, w = gray.shape[:2]
            M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), ang, 1.0)
            gray = cv2.warpAffine(gray, M, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
            changed = True
        if _need_clahe(gray):
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            gray = clahe.apply(gray)
            changed = True
        if _need_denoise(gray):
            gray = cv2.medianBlur(gray, 3)
            changed = True
        if not changed:
            return image
        if gray.ndim == 2:
            gray = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        return gray
    except Exception:
        return image


class OcrUnavailable(RuntimeError):
    pass


def available() -> bool:
    """OCR 组件是否可用。"""
    global _ENGINE, _ENGINE_FAILED, _ENGINE_FAIL_REASON
    if _ENGINE is not None:
        return True
    if _ENGINE_FAILED:
        return False
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except Exception:
        _ENGINE_FAILED = True
        _ENGINE_FAIL_REASON = "组件未安装（import rapidocr_onnxruntime 失败）"
        return False
    return True


def _unavailable_text() -> str:
    """按失败原因给出**可操作**的提示（r86）。

    组件缺失与资源不足是两类完全不同的故障，提示必须分开：
    前者去装包，后者去释放内存——混为一谈会让用户白折腾。
    """
    if not _ENGINE_FAIL_REASON:
        return "OCR 组件不可用（未安装 rapidocr-onnxruntime）"
    if _ENGINE_RETRYABLE:
        return ("OCR 引擎初始化失败（系统资源不足）：%s\n"
                "提示：这不是缺组件，而是内存额度（RAM + 页文件）不够。\n"
                "  1) 关掉占用内存的其他程序（浏览器 / 虚拟机 / 视频工具等）后重试；\n"
                "  2) 或把 Windows 页文件调大（本机若被固定成 4GB，改成系统托管或 16-24GB）；\n"
                "  3) 若本批不需要人名识别，可用 --ner dict（词典档）省出约 490MB 内存。"
                % _ENGINE_FAIL_REASON)
    return "OCR 引擎初始化失败：%s" % _ENGINE_FAIL_REASON


def _is_resource_failure(text: str) -> bool:
    """判断异常是否属于「资源不足」类（内存/分配失败）——这类可重试。"""
    low = text.lower()
    if "memoryerror" in low or "out of memory" in low:
        return True
    if "bad allocation" in low:
        return True
    if "cannot allocate" in low or "alloc" in low and "fail" in low:
        return True
    if "insufficient memory" in low or "not enough memory" in low:
        return True
    return False


def get_engine(logger: Optional[Callable[[str], None]] = None):
    """懒加载 OCR 引擎（首次调用会下载模型，约 15MB）。

    r63：在已测得的 rec_batch_num 最优格点处重建 TextRecognizer，
    识别结果与默认完全一致（只改切块大小、不改动输出），提速约 14%。
    r85：加双重检查锁。无锁时并发线程会同时构造 RapidOCR，
    onnxruntime 会话初始化互相冲突（bad allocation / 模型加载失败），
    并把 _ENGINE_FAILED 永久置位；加锁后全程只构造一次，
    单线程语义零变化。
    """
    global _ENGINE, _ENGINE_FAILED, _ENGINE_FAIL_REASON, _ENGINE_RETRYABLE
    global _ENGINE_RETRY_COUNT
    if _ENGINE is not None:
        return _ENGINE
    if _ENGINE_FAILED:
        if not _ENGINE_RETRYABLE or _ENGINE_RETRY_COUNT >= _MAX_INIT_RETRY:
            raise OcrUnavailable(_unavailable_text())
        # 资源类失败：允许有限次重试（关闭占内存程序后可能成功）
        _ENGINE_RETRY_COUNT += 1
        _ENGINE_FAILED = False
    with _ENGINE_LOCK:
        # 持锁复查：等待期间其它线程可能已完成初始化
        if _ENGINE is not None:
            return _ENGINE
        if _ENGINE_FAILED:
            raise OcrUnavailable(_unavailable_text())
        try:
            from rapidocr_onnxruntime import RapidOCR

            if logger:
                logger("正在初始化 OCR 引擎（首次使用需下载模型，请稍候）…")
            _ENGINE = RapidOCR(return_word_box=True)
            # 文字识别器按最优切块大小重建。
            # r891：rapidocr 1.4.x 把 text_recognizer 改名 text_rec（两者都带
            # rec_batch_num）；getattr 双名兼容，1.2.3 行为零变化。
            rec = getattr(_ENGINE, "text_recognizer", None)
            if rec is None:
                rec = getattr(_ENGINE, "text_rec", None)
            if rec is not None and _REC_BATCH_NUM and hasattr(rec, "rec_batch_num"):
                rec.rec_batch_num = _REC_BATCH_NUM
            if logger:
                logger("OCR 引擎就绪（rec batch=%d）" % _REC_BATCH_NUM)
            return _ENGINE
        except Exception as exc:
            # r86：记录真实原因，并区分「资源不足」（可重试）与
            # 「组件/模型损坏」（钉死）。错误信息不再一律说「未安装」。
            reason = str(exc) or exc.__class__.__name__
            _ENGINE_FAIL_REASON = reason[:300]
            _ENGINE_RETRYABLE = _is_resource_failure(_ENGINE_FAIL_REASON)
            _ENGINE_FAILED = True
            raise OcrUnavailable(_unavailable_text()) from exc


def _normalize_image(image):
    """
    把 rapidocr 不认识的输入（主要是 PIL Image）转成它能接受的格式。

    rapidocr 的 OCR() 只接受 str / bytes / pathlib.Path / numpy.ndarray，
    直接传 PIL.Image 会报 "img type ... does not in (...)"。
    PIL Image -> BGR 的 numpy 数组（和 cv2.imread 的默认通道顺序一致）。
    """
    # 已经是 rapidocr 支持的格式，原样返回
    if isinstance(image, (str, bytes, Path)):
        return image
    if isinstance(image, np.ndarray):
        return image
    # PIL.Image（含 PngImageFile / JpegImageFile 等子类）
    try:
        from PIL import Image
    except Exception:
        return image
    if isinstance(image, Image.Image):
        arr = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()  # RGB -> BGR
        return arr
    return image


# OCR 字符级容错开关（r57：借鉴专利 CN121809474A 的「全半角归一 + OCR 变体容错」）。
# 全角→半角、数字间空格删除已由 textnorm.FoldedText 覆盖；这里只补
# 「易混字母↔数字」这一种 OCR 高频误读。
NORMALIZE_OCR_TEXT = True

# 易混字母 → 数字（仅取最稳健的子集）：
#   · 0↔O/o、1↔l/I/i 是最常见、最高频的 OCR 数字位误读（身份证/手机号/银行卡重灾区）；
#   · |（竖线）常被识成 1。
# 故意不含 2/Z、5/S、6/G、7/T、8/B 等：它们虽也偶发，但更易误改合法文本
# （如「S5 手机」「B8 电池」「T7 旅行」），收益/风险不划算。
# 替换只在「该字母紧邻数字（可跳过中间空白）」时触发——名字「欧阳」(O 后接汉字)、
# 普通英文词不会被误改；即便偶有错换，也只产出另一串「非 PII 文本」（不触发任何
# 匹配），绝不会造成误脱敏。
_CONFUSABLE_TO_DIGIT = {
    "O": "0", "o": "0",
    "l": "1", "I": "1", "i": "1", "|": "1",
}


def _neighbor_is_digit(chars: list, i: int, n: int, step: int) -> bool:
    """从 i 出发沿 step 方向找第一个非空白字符，判断其是否为数字。

    OCR 常在数字串里插空格（"4408 0241"），邻位判定需跳过这些空白，
    才能把「4 O2」里的 O 识别为紧邻数字 4。
    """
    j = i + step
    while 0 <= j < n:
        c = chars[j]
        if c.isspace():
            j += step
            continue
        return c.isdigit()
    return False


def normalize_ocr_text(text: str) -> str:
    """OCR 文本字符级容错：易混字母在「紧邻数字（跳过空白）」时替换为数字。

    关键不变量：**长度不变、空白不变、逐字符 1:1 映射**。
    下游像素涂黑按「字符索引 ÷ 总字符数」比例定位，只要字符数/空白布局不变，
    归一化前后涂黑的像素区域完全一致——本函数只改变「哪些文本被识别成 PII」，
    不改变「命中后涂黑在哪里」。

    例子：
        "4408O241..."（OCR 把 0 识成 O）→ "44080241..."（O 两侧皆数字）
        "l3800138000"（OCR 把 1 识成 l）→ "13800138000"（l 在行首、右邻数字）
        "O阳..."（名字首字母，O 后接汉字）→ 不变（不邻数字）
        "IOS9001"（O/I 不邻数字）→ 不变
        " 4 O2 "（数字间误插空格）→ " 4 02 "（O 左侧跳过空白是数字 4）
    """
    if not NORMALIZE_OCR_TEXT or not isinstance(text, str) or not text:
        return text
    chars = list(text)
    n = len(chars)
    for i, ch in enumerate(chars):
        rep = _CONFUSABLE_TO_DIGIT.get(ch)
        if rep is None:
            continue
        if _neighbor_is_digit(chars, i, n, -1) or _neighbor_is_digit(chars, i, n, +1):
            chars[i] = rep
    return "".join(chars)


# ---------------------------------------------------------------------------
# 结构化 PII 的 OCR 校验位纠错回写（r76：与 r57 字符容错互补）。
#
# r57 只做「邻位数字侧的易混字母→数字」启发式，会漏非邻位误读、也可能在非 PII
# 串上误改。r76 改为「校验位强验证」：只有当把某个易混字符还原后，整串正好通过
# 身份证/USCC/银行卡的校验算法，才采纳该修正。
# 不变量：逐字符 1:1 还原（长度不变）→ 命中后涂黑像素区域不变；
# 只对「能被校验位确认的串」动手，对随机数字串零改动 → 零新增 FP 风险。
# ---------------------------------------------------------------------------
REPAIR_STRUCTURED_OCR = True
# 观察字符（OCR 实际读到的）→ 其应为的字符（OCR 误读方向）
_REPAIR_FIX = {
    "O": "0", "o": "0",
    "I": "1", "l": "1", "i": "1", "|": "1",
    "Z": "2", "z": "2",
    "S": "5", "s": "5",
    "G": "6", "g": "6",
    "T": "7", "t": "7",
    "B": "8", "b": "8",
}
_ALNUM_RE = re.compile(r"[0-9A-Za-z]+")


def _repair_single(run: str):
    """对单个字母数字串尝试校验位纠错；无法确认则返回 None。"""
    if not run:
        return None
    def norm(s: str) -> str:
        return "".join(_REPAIR_FIX.get(ch, ch) for ch in s)
    try:
        from .. import rules

        if len(run) == 18:
            cand = norm(run)
            if rules.is_valid_id_card(cand) or rules.is_valid_uscc(cand):
                return cand
        if 13 <= len(run) <= 20:
            cand = norm(run)
            if cand.isdigit() and rules.luhn_ok(cand):
                return cand
    except Exception:
        return None
    return None


def _repair_structured(text: str):
    """在 OCR 文本里对结构化 PII 串做校验位纠错回写（长度守恒，逐字符 1:1）。"""
    if not REPAIR_STRUCTURED_OCR or not isinstance(text, str) or not text:
        return text
    out = text
    for m in _ALNUM_RE.finditer(text):
        run = m.group(0)
        fixed = _repair_single(run)
        if fixed and fixed != run:
            out = out[:m.start()] + fixed + out[m.end():]
    return out


def _repair_boxes(boxes):
    if not REPAIR_STRUCTURED_OCR:
        return boxes
    return [(box, _repair_structured(text), score) for box, text, score in boxes]


def _parse_boxes(data) -> List[Tuple[List, str, float]]:
    """把 rapidocr 的返回（或其中某一支）解析成 [(box, text, score), ...]。

    对元素做防御性检查：rapidocr 不同版本返回的 word_result 可能是浮点数列表
    （如耗时/置信度聚合），直接 len() 会抛 'float' has no len()，这里跳过非
    [box, text, score] 结构的元素。
    """
    out: List[Tuple[List, str, float]] = []
    if not data:
        return out
    for item in data:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        box, text = item[0], item[1]
        if not isinstance(text, str):
            continue
        score = float(item[2]) if len(item) > 2 and item[2] is not None else 1.0
        out.append((box, text, score))
    return out


def _call_engine(image):
    """调用引擎并统一返回 (result, word_result)，兼容不同返回形态。

    r171：RCS_SERIAL_OCR=1 时把 session.Run() 串行化（默认关、零行为变化）。
    get_engine() 在锁外先完成懒加载，避免持锁等待初始化、也避免双锁嵌套。
    """
    if ENHANCE_OCR_IMAGE:
        image = _enhance_image(image)
    if ADVANCED_PREPROCESS:
        image = _advanced_preprocess(image)
    payload = _normalize_image(image)
    engine = get_engine(None)
    if _SERIAL_OCR:
        with _INFER_LOCK:
            raw = engine(payload)
    else:
        raw = engine(payload)
    if isinstance(raw, tuple):
        result = raw[0]
        word_result = raw[1] if len(raw) > 1 else None
    else:
        result = raw
        word_result = None
    return result, word_result


# ---------------------------------------------------------------- 大图像素预算
def _image_size(image: Any) -> Optional[Tuple[int, int]]:
    """读取图像的 (height, width)，无法判定时返回 None。

    Args:
        image: np.ndarray / PIL.Image.Image，或引擎传入的其它对象。

    Returns:
        (h, w) 或 None；对不具备二维尺寸的对象绝不猜测。
    """
    try:
        if isinstance(image, np.ndarray):
            if image.ndim < 2:
                return None
            return int(image.shape[0]), int(image.shape[1])
        # np.ndarray 也有 .size（元素总数，int），必须要求是二元组，
        # 否则会把标量当成 (w, h) 解包。
        size = getattr(image, "size", None)
        if isinstance(size, (tuple, list)) and len(size) == 2:
            return int(size[1]), int(size[0])
    except Exception:
        pass
    return None


def _image_budget_scale(image: Any) -> float:
    """计算送入 OCR 引擎的缩放系数；预算内的小图恒为 1.0（路径零变化）。

    Args:
        image: 待推理图像。

    Returns:
        (0.05, 1.0] 内的等比缩放系数。
    """
    dims = _image_size(image)
    if dims is None:
        return 1.0
    h, w = dims
    if h <= 0 or w <= 0:
        return 1.0
    scale = min(1.0,
                MAX_OCR_SIDE / float(max(h, w)),
                (MAX_OCR_PIXELS / float(h * w)) ** 0.5)
    return max(0.05, scale)


def _downscale_image(image: Any, scale: float) -> Any:
    """等比缩小图像并保持输入类型。

    OpenCV 对 int64/bool 等 dtype 会抛错，此时退化为 numpy 索引切片；
    仍无法处理才返回原图。**调用方必须按实际输出尺寸算还原倍率**，
    不能假设本函数一定生效。

    Args:
        image: np.ndarray / PIL Image / 其它对象。
        scale: 等比缩放系数；>= 1.0 时原样返回。

    Returns:
        缩小后的图像（类型同输入），失败时返回原图。
    """
    if scale >= 1.0:
        return image
    try:
        if isinstance(image, np.ndarray) and image.ndim >= 2:
            h, w = image.shape[:2]
            nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
            if cv2 is not None:
                try:
                    return cv2.resize(image, (nw, nh), interpolation=cv2.INTER_AREA)
                except Exception:
                    pass  # 不支持的 dtype → 下面的 numpy 兜底
            ys = np.linspace(0, h - 1, nh).astype(int)
            xs = np.linspace(0, w - 1, nw).astype(int)
            if image.ndim == 2:
                return image[np.ix_(ys, xs)]
            return image[ys][:, xs]
        if hasattr(image, "resize"):
            from PIL import Image
            w, h = image.size
            # Pillow 13 仍有 Image.LANCZOS；留 fallback 防未来别名被移除。
            resample = getattr(Image, "LANCZOS", 1)
            return image.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                                resample)
    except Exception:
        pass
    return image


def _rescale_boxes(boxes: List[Tuple[List, str, float]],
                   inv: float) -> List[Tuple[List, str, float]]:
    """把缩小图上得到的框坐标等比还原到原图坐标系。

    Args:
        boxes: [(box, text, score), ...]，box 可为 ndarray 或点列表。
        inv: 原图 / 推理图的实际尺寸倍率。

    Returns:
        坐标已还原的同构列表；inv=1.0 时原样返回。
    """
    if inv == 1.0 or len(boxes) == 0:
        return boxes
    out: List[Tuple[List, str, float]] = []
    for box, text, score in boxes:
        try:
            if isinstance(box, np.ndarray):
                nb: Any = box.astype(float) * inv
            else:
                nb = [[float(p[0]) * inv, float(p[1]) * inv] for p in box]
        except Exception:
            nb = box
        out.append((nb, text, score))
    return out


def _unrotate_boxes(boxes: List[Tuple[List, str, float]], image: Any) -> List[Tuple[List, str, float]]:
    """J-0063：把 deskew 旋转图上得到的框坐标逆旋转回原图坐标系。

    根因：``_advanced_preprocess`` 的倾斜校正用 ``warpAffine`` 旋转图像但
    **尺寸不变**，故 ``_infer_with_budget`` 的 inv（仅按尺寸算）无法反映这次
    旋转。OCR 在旋正图上找框，而涂黑在原图上画（image_handler 用原始 img），
    坐标系差一个旋转角 → 框盖歪、敏感字漏脱（fail-open）。

    解法：对原图复算一次 deskew 角（``_estimate_skew_angle`` 是纯函数、只在
    缩略图上算，开销可忽略），把每个框绕图心逆旋转还原。正常页角度
    为 0（未触发 deskew）时原样返回，零行为变化、零产物字节影响。

    r386 审计轮修复两处致命缺陷：
      ① 原「仅处理 np.ndarray」守卫使 PIL.Image 输入（生产主流）恒跳过 → 死代码；
         改为兼容 PIL（转灰度数组）。
      ② 旋转方向错误：deskew 用 cv2.getRotationMatrix2D(center, +ang)，
         其逆变换在屏幕坐标系（y 向下）对应数学旋转 +ang，而非 -ang；
         原 -ang 等于再正转一次（实测偏到 2×ang）。改为 +ang。

    Args:
        boxes: [(box, text, score), ...]，坐标已由 _rescale_boxes 还原到
               deskew 图（尺寸与原图相同）。
        image: 送入 word_boxes 的原始图像（未增强/未旋转），PIL 或 ndarray。

    Returns:
        坐标已逆旋转回原图坐标系的同构列表。
    """
    if not boxes or not ADVANCED_PREPROCESS or cv2 is None:
        return boxes
    dims = _image_size(image)
    if dims is None:
        return boxes
    try:
        # 兼容 PIL.Image 与 ndarray：统一转灰度 ndarray 供角度估计。
        if isinstance(image, np.ndarray):
            gray = _to_gray(image)
        else:
            gray = np.asarray(image.convert("L")) if hasattr(image, "convert") else np.asarray(image)
        if gray.size == 0:
            return boxes
        ang = _estimate_skew_angle(gray)
    except Exception:
        return boxes  # 角度复算失败则原样返回（不引入新失败点）
    if abs(ang) < _DESKEW_MIN_ANGLE or abs(ang) > _DESKEW_MAX_ANGLE:
        return boxes  # 与 _advanced_preprocess 的门控完全一致：未 deskew 则无需逆旋转
    h, w = gray.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    rad = math.radians(ang)  # r386：+ang 才是 deskew(+ang) 的逆（实测验证）
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    out: List[Tuple[List, str, float]] = []
    try:
        for box, text, score in boxes:
            points = box if isinstance(box, list) else box.tolist()
            nb = []
            for p in points:
                x, y = float(p[0]) - cx, float(p[1]) - cy
                # clamp 到图像边界，防止旋转后极端角把框推出画面（涂黑越界无意义）
                nb.append([min(w, max(0.0, x * cos_a - y * sin_a + cx)),
                           min(h, max(0.0, x * sin_a + y * cos_a + cy))])
            out.append((nb, text, score))
    except Exception:
        return boxes  # 单个框解析失败整体原样返回，保证不破坏下游
    return out


def _is_oom_exception(exc: BaseException) -> bool:
    """判断异常是否为内存受限（只有这类才值得降采样重试）。

    除显式的 MemoryError / bad allocation 外，onnxruntime 在内存受限时常抛
    通用的 ``ONNXRuntime inferece failed.``（注意上游拼写错误），并不含
    bad allocation 关键词。实测 7.91GB 机器上多路大图并发 OCR 会触发该
    形态；若只给 1 次重试，降采样力度不足会直接 0 框按失败处理。把该形态
    也归为内存受限，获得 3 级降采样（1/2、1/4、1/8）自愈机会。
    """
    if isinstance(exc, MemoryError):
        return True
    msg = str(exc).lower()
    return any(k in msg for k in (
        "bad allocation", "bad_alloc", "out of memory",
        "insufficient memory", "not enough memory",
        # onnxruntime 通用推理失败（含上游拼写错误形态）
        "inferece failed", "inference failed",
    ))


def _inv_ratio(orig: Optional[Tuple[int, int]],
               work: Optional[Tuple[int, int]]) -> float:
    """按【实际】图像尺寸计算框坐标还原倍率。

    降采样可能因 dtype / 格式不支持而静默失效；此时必须返回 1.0，
    否则坐标会被整体放大、涂黑位置偏移，反而造成漏脱敏。
    宽高比例因整数截断略有差异，取均值把误差压到亚像素级。
    """
    if not orig or not work:
        return 1.0
    oh, ow = orig
    wh, ww = work
    if min(oh, ow, wh, ww) <= 0:
        return 1.0
    return 0.5 * (oh / wh + ow / ww)


_MAX_OOM_RETRIES = 3  # 连续 OOM 时最多再降 3 级（1/2、1/4、1/8）


def _infer_with_budget(
    image: Any,
    logger: Optional[Callable[..., Any]] = None,
) -> Tuple[Any, Any, float]:
    """带像素预算的推理，内存不足时逐级降采样自愈。

    预算内的小图与改动前完全等价（正常路径零变化）；超预算大图先按
    预算降采样。内存分配异常时每次减半重试，最多
    ``_MAX_OOM_RETRIES`` 级；其它瞬时异常最多重试一次。7.91GB 机器上
    内存压力会随前序页面波动，单次重试不足以覆盖，静默返回 0 框会被
    上层当成「干净页」。

    r87：降级会被**计数**（模块级 ``_DEGRADED_FRAMES``）。实测在提交
    额度仅 1GB 的环境里，OCR 因内存不足降采样后**少识别 7~8 处**，
    而流程「看起来成功」——这属静默质量退化，必须能在报告里显式提示，
    否则用户无从察觉漏脱。

    Args:
        image: 原始图像。
        logger: 可选日志回调，降级时输出提示，避免静默失败。

    Returns:
        (result, word_result, inv)，inv 为还原到原图坐标的实际倍率。

    Raises:
        Exception: 重试次数用尽、或降采样已无法再缩小时原样抛出。
    """
    global _DEGRADED_FRAMES
    orig = _image_size(image)
    scale = _image_budget_scale(image)
    work = _downscale_image(image, scale)
    attempts = 0
    while True:
        try:
            result, word_result = _call_engine(work)
            break
        except Exception as exc:
            # OOM 允许多级降级；其它瞬时异常（并发会话冲突、ORT 内部错误）
            # 最多重试一次。重试仍失败则原样抛出，不掩盖真实错误。
            limit = _MAX_OOM_RETRIES if _is_oom_exception(exc) else 1
            if attempts >= limit:
                raise
            smaller = _downscale_image(work, 0.5)
            if _image_size(smaller) == _image_size(work):
                raise  # 降采样未生效，重试没有意义
            work = smaller
            attempts += 1
            _DEGRADED_FRAMES += 1
            dims = _image_size(work)
            if callable(logger) and dims:
                logger("OCR 推理异常（%s: %s），降至 %sx%s 重试（%d/%d）" % (
                    type(exc).__name__, str(exc)[:200],
                    dims[1], dims[0], attempts, limit))
    return result, word_result, _inv_ratio(orig, _image_size(work))


def degraded_frames() -> int:
    """本次运行中因资源不足而降级识别的图片张数（r87）。

    >0 意味着这些图是以更小分辨率识别的，小字可能漏识——报告需显式提示。
    """
    return _DEGRADED_FRAMES


def reset_degraded() -> None:
    """清零降级计数（每次批处理开始时调用）。"""
    global _DEGRADED_FRAMES
    _DEGRADED_FRAMES = 0


def detect(image, logger=None) -> List[Tuple[List, str, float]]:
    """返回 [(box, text, score), ...]（行级框，足够脱敏使用）。"""
    get_engine(logger)  # 提前触发「正在初始化」日志
    result, _, inv = _infer_with_budget(image, logger)
    boxes = _rescale_boxes(_repair_boxes(_parse_boxes(result)), inv)
    return _unrotate_boxes(boxes, image)  # J-0063：deskew 旋转回原图坐标系


# ---------------------------------------------------------------------------
# 文本型水印剔除（r115：防「水印文字混入正文产生假实体」）。
#
# 干扰面：扫描件常见浅色斜向重复水印（如「内部使用」「XXX 档案」），
# OCR 会把水印文字当正文检出，混进文本流后与相邻正文拼接，可能造出
# 假电话/假证件片段（误报），也打断正文相邻行的连续性。
#
# 两条剔除路径，均需先满足**全局门槛**：
#   · 页面上存在 >= 3 个近水平框（证明正文主流方向水平；若整页所有框
#     都倾斜 → 多半是扫描斜页，一律不判水印，防止漏脱敏）。
#
# 路径 A（文本重复）：归一化文本（去全部空白）重复 >= 2 次 **且** 该组
#   所有框倾角 >= 8°。
# 路径 B（共线簇，覆盖 OCR 失真）：斜框（倾角 >= 8°）中按角度 ±3° 聚簇，
#   簇内 >= 3 个框且中心点共线（水印常沿对角线均匀排列；OCR 对浅色斜
#   向文字常给出失真但不相同的文本，路径 A 漏掉时由 B 兜底）。簇内
#   下限取 3：两点天然共线，两个同角度斜排正文不构成水印证据。
# 两条路径都只剔除斜框，水平正文框永不受影响。
# ---------------------------------------------------------------------------
WATERMARK_MIN_ANGLE = 8.0
WATERMARK_MIN_REPEAT = 2
WATERMARK_MIN_MAINSTREAM = 3
WATERMARK_ANGLE_TOL = 3.0      # 簇内角度容差（度）
_WATERMARK_DROPPED = 0
_WATERMARK_LOCK = threading.Lock()


def _box_angle_deg(box) -> float:
    """4 点框上沿与水平线的夹角绝对值（度）。解析失败返回 0（按水平处理）。"""
    try:
        x0, y0 = float(box[0][0]), float(box[0][1])
        x1, y1 = float(box[1][0]), float(box[1][1])
    except Exception:
        return 0.0
    dx = x1 - x0
    if -1e-6 < dx < 1e-6:
        return 90.0
    return abs(math.degrees(math.atan2(y1 - y0, dx)))


def _box_center(box):
    """4 点框中心点。解析失败返回 (0, 0)。"""
    try:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
    except Exception:
        return (0.0, 0.0)
    return (sum(xs) / 4.0, sum(ys) / 4.0)


def _centers_collinear(centers, tol: float) -> bool:
    """中心点是否近似共线（首末两点定线，各点到直线距离 <= tol）。

    需 >= 3 个点：两点天然共线（连线即直线），簇内只有 2 个框时
    不能据此判水印（两个同角度斜排正文不是水印）。
    """
    if len(centers) < 3:
        return False
    (x0, y0) = centers[0]
    (x1, y1) = centers[-1]
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return False
    for (x, y) in centers:
        dist = abs(dy * (x - x0) - dx * (y - y0)) / length
        if dist > tol:
            return False
    return True


def filter_watermark_boxes(boxes):
    """剔除文本型水印框。返回 (保留框列表, 剔除数)。

    保守设计：对无水印页面零作用（全局水平主流门槛 + 两条路径均只
    动斜框）。剔除数累计进全局计数器（线程安全，供报告提示）。
    """
    if not boxes:
        return boxes, 0
    # 全局门槛：正文主流方向必须水平，否则视为扫描斜页，不做任何剔除
    angles = [_box_angle_deg(it[0]) for it in boxes]
    mainstream = sum(1 for a in angles if a < WATERMARK_MIN_ANGLE)
    if mainstream < WATERMARK_MIN_MAINSTREAM:
        return boxes, 0

    drop = set()
    # 路径 A：重复文本组
    groups: dict = {}
    for idx, item in enumerate(boxes):
        text = item[1] if len(item) > 1 else ""
        if not isinstance(text, str):
            continue
        key = "".join(text.split())
        if not key:
            continue
        groups.setdefault(key, []).append(idx)
    for _key, idxs in groups.items():
        if len(idxs) < WATERMARK_MIN_REPEAT:
            continue
        if all(angles[i] >= WATERMARK_MIN_ANGLE for i in idxs):
            drop.update(idxs)

    # 路径 B：斜框共线簇（覆盖 OCR 对同一水印给出失真文本的场景）。
    # 在**全部**斜框上聚类（不排除路径 A 已判定的，否则 A 剔除部分后会
    # 破坏 B 的簇，使失真的同组水印漏网；两路径取并集）。
    slanted = [i for i in range(len(boxes)) if angles[i] >= WATERMARK_MIN_ANGLE]
    if len(slanted) >= 3:
        slanted.sort(key=lambda i: angles[i])
        # 按角度连续分组（相邻差 <= 容差）
        clusters: List[List[int]] = [[slanted[0]]]
        for i in slanted[1:]:
            if abs(angles[i] - angles[clusters[-1][-1]]) <= WATERMARK_ANGLE_TOL:
                clusters[-1].append(i)
            else:
                clusters.append([i])
        # 共线容差：平均框高（斜向水印框自身高度），下限 15px
        tol = 15.0
        for i in slanted:
            try:
                ys = [float(p[1]) for p in boxes[i][0]]
                tol = max(tol, (max(ys) - min(ys)) * 0.6)
            except Exception:
                pass
        for cl in clusters:
            if len(cl) < 3:
                continue
            centers = [_box_center(boxes[i][0]) for i in cl]
            if _centers_collinear(centers, tol):
                drop.update(cl)

    if not drop:
        return boxes, 0
    global _WATERMARK_DROPPED
    with _WATERMARK_LOCK:
        _WATERMARK_DROPPED += len(drop)
    kept = [it for i, it in enumerate(boxes) if i not in drop]
    return kept, len(drop)


def watermark_dropped() -> int:
    """累计剔除的水印框数（每次批处理开始时 reset）。"""
    return _WATERMARK_DROPPED


def reset_watermark() -> None:
    """清零水印剔除计数（每次批处理开始时调用）。"""
    global _WATERMARK_DROPPED
    with _WATERMARK_LOCK:
        _WATERMARK_DROPPED = 0


# ---------------------------------------------------------------------------
# 红章遮盖文字恢复（J-0259：red-ink suppression）。
#
# 问题：案卷红章（公章/红头）压在黑色正文上时，扫描图上章下文字与红墨混色，
# OCR 主通道读出乱码或低置信文本 → 规则匹配不上 → 章下 PII 不涂黑（漏脱）。
#
# 原理：半透明红墨（α·ink + (1-α)·底色）叠在黑字上时，章下文字像素的
# G/B 分量 ≈ α·ink_G（恒为暗，≤25），而纸上红墨 G = 255-230α（57~186 灰幽灵）
# ——G 通道里正文连续暗、红墨半透明灰，章下文字「浮出」。R 通道不可用：
# 章下文字 R≈α·ink_R 与纸上红墨 R 只差 ~30 级且同向偏亮，文字被提亮断裂。
# 取 G 通道做第二遍推理，两遍结果按框合并：第二遍框仅在「与膨胀后红色
# 掩膜面积重叠≥5%」且置信度达标时采纳；页面无红 / 红占比异常 / 第二遍
# 失败时原样返回主框（零行为变化）。
#
# 保守边界：
#   * 主通道结果永不删改——第二遍只做增量，宁可重复涂黑不可漏涂；
#   * 红色文字（红头标题）在 G 通道灰幽灵化且阈值漂白 → 第二遍不会为它
#     产出可用框，主通道照常识别，红字内容不受影响；
#   * 恢复框不做水印剔除（红字在 G 通道被漂白，物理上不可能成为恢复框；
#     章下正文误判为水印属 fail-open 方向，不做剔除）；
#   * 确定性：HSV / 二值化 / 膨胀 / 合并全程无随机，同一输入恒得同一输出。
# ---------------------------------------------------------------------------
# RCS_REALSEAL=0 可运维侧一键关闭（默认开；无红页只付掩膜计算约 10ms）。
def _env_enabled(name: str, default: bool = True) -> bool:
    """读布尔环境变量：未设置取 default；"0/false/no/off" 视为关。"""
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


RED_SEAL_RECOVER = _env_enabled("RCS_REALSEAL")
# 红色像素占比门控：低于下限=页面无章（跳过第二遍推理）；高于上限=满页红
#（反色/纯红图），通道法失效，跳过。
_RED_RATIO_MIN = 0.002
_RED_RATIO_MAX = 0.50
# 掩膜计算前把最长边压到该值以内（与 seal_detect._MAX_SIDE 同思路，
# HSV 转换省 3 倍内存；框中心按比例映射回掩膜坐标系）。
_RED_MASK_MAX_SIDE = 1600
# 恢复框置信度下限：第二遍图像对比度分布与主通道不同，阈值过松会收进噪点框。
_RED_SCORE_MIN = 0.5
# 框与（膨胀后）红色掩膜的最小面积重叠率：印章是环状，穿过印章的文本行
# 中心可能落在环内空白（无红像素），只查中心会漏掉整行穿越的恢复。
# 5% 约等于「框内确有红墨压字」；重复框在下游幂等无害（同文本同 spans），
# 宁可多收不可漏收。
_RED_BOX_OVERLAP_MIN = 0.05
# 单页恢复框上限（防御性：第二遍病态输出时不至于无限追加）。
_RED_MAX_RECOVER = 100
_RECOVERED_TOTAL = 0
_RECOVERED_LOCK = threading.Lock()


def _to_bgr_array(image):
    """把 word_boxes 的输入（PIL / ndarray）统一成 BGR ndarray；失败返回 None。

    灰度图（PIL "L" / 2 维 ndarray）无色彩信息，返回 None（不可能有红章）。
    """
    if isinstance(image, np.ndarray):
        if image.ndim == 3 and image.shape[2] == 3:
            return image
        return None
    try:
        from PIL import Image
    except Exception:
        return None
    if isinstance(image, Image.Image):
        try:
            if image.mode != "RGB":
                image = image.convert("RGB")
            return np.asarray(image)[:, :, ::-1].copy()  # RGB -> BGR
        except Exception:
            return None
    return None


def _red_pixel_mask(bgr):
    """红色像素掩膜（uint8 0/255，已缩小并闭运算）与红色占比。

    HSV 阈值与 seal_detect 同口径（红跨 0/180 边界取两段并集）；
    闭运算连接断开的印泥笔画，让章下文字落在掩膜邻域内。
    """
    h, w = bgr.shape[:2]
    scale = min(1.0, _RED_MASK_MAX_SIDE / float(max(h, w)))
    if scale < 1.0:
        small = cv2.resize(
            bgr, (max(1, int(w * scale)), max(1, int(h * scale))),
            interpolation=cv2.INTER_AREA)
    else:
        small = bgr
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    low = cv2.inRange(hsv, (0, 70, 50), (12, 255, 255))
    high = cv2.inRange(hsv, (168, 70, 50), (180, 255, 255))
    mask = cv2.bitwise_or(low, high)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    ratio = float(np.count_nonzero(mask)) / float(max(1, mask.size))
    return mask, ratio


def _recover_red_seal_boxes(boxes, image, logger=None):
    """红章遮盖文字恢复：G 通道第二遍推理，返回 (合并后框列表, 恢复数)。

    任何一步失败都返回 (原框列表, 0)——恢复是增量增强，绝不拖垮主通道。
    """
    if not RED_SEAL_RECOVER or cv2 is None:
        return boxes, 0
    bgr = _to_bgr_array(image)
    if bgr is None or min(bgr.shape[:2]) < 32:
        return boxes, 0
    try:
        mask, ratio = _red_pixel_mask(bgr)
        if not (_RED_RATIO_MIN <= ratio <= _RED_RATIO_MAX):
            return boxes, 0
        # G 通道 + 幽灵自适应二值化：半透明红墨下章下文字恒暗（G ≈ α·ink_G
        # ≤ 25），纸上红墨是灰幽灵（G = 255-230α）。以红掩膜像素 G 的 60
        # 分位估幽灵亮度（多数红墨压在纸上、少数压在字上），取中点为阈值
        # ——文字（含章下部分）连续保黑、红墨整片漂白，章下文字浮出。
        # 实测（J-0259 验证脚本，α=220/240）：二值化载荷完整读出被章压住
        # 的 18 位证件号；CLAHE/原始 G 通道均读花（点号断裂）不可用。
        g_ch = bgr[:, :, 1]
        mh, mw = mask.shape[:2]
        g_small = (cv2.resize(g_ch, (mw, mh), interpolation=cv2.INTER_AREA)
                   if (mh, mw) != g_ch.shape[:2] else g_ch)
        red_g = g_small[mask > 0]
        if red_g.size == 0:
            return boxes, 0
        ghost = float(np.percentile(red_g, 60))
        thr = min(140.0, max(30.0, (30.0 + ghost) * 0.5))
        _, bw_img = cv2.threshold(g_ch, thr, 255, cv2.THRESH_BINARY)
        payload = cv2.cvtColor(bw_img, cv2.COLOR_GRAY2BGR)
        result, word_result, inv = _infer_with_budget(payload, logger)
        extra = _rescale_boxes(_repair_boxes(_parse_boxes(result)), inv)
        if not extra and word_result is not None:
            extra = _rescale_boxes(_repair_boxes(_parse_boxes(word_result)), inv)
        extra = _unrotate_boxes(extra, payload)
    except Exception:
        return boxes, 0
    if not extra:
        return boxes, 0
    # 掩膜坐标换算（掩膜在缩小图上，框在原图坐标系）。
    mh, mw = mask.shape[:2]
    bh, bw = bgr.shape[:2]
    sy, sx = mh / float(bh), mw / float(bw)
    # 膨胀掩膜：允许框略越出红笔画（章下文字与红墨相邻）。
    k = max(3, int(round(min(mh, mw) * 0.01)))
    dil = cv2.dilate(mask, np.ones((k, k), np.uint8)) > 0

    def _red_overlap(box) -> float:
        """框四点外接矩形内，落在膨胀红掩膜里的像素占比。"""
        try:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            mx0 = max(0, int(min(xs) * sx))
            mx1 = min(mw, int(max(xs) * sx) + 1)
            my0 = max(0, int(min(ys) * sy))
            my1 = min(mh, int(max(ys) * sy) + 1)
            if mx1 <= mx0 or my1 <= my0:
                return 0.0
            sub = dil[my0:my1, mx0:mx1]
            return float(np.count_nonzero(sub)) / float(sub.size)
        except Exception:
            return 0.0

    kept = []
    for box, text, score in extra:
        if len(kept) >= _RED_MAX_RECOVER:
            break
        if score < _RED_SCORE_MIN or not text or not text.strip():
            continue
        if _red_overlap(box) < _RED_BOX_OVERLAP_MIN:
            continue
        kept.append((box, text, score))
    if not kept:
        return boxes, 0
    global _RECOVERED_TOTAL
    with _RECOVERED_LOCK:
        _RECOVERED_TOTAL += len(kept)
    if callable(logger):
        logger("红章区恢复 %d 处遮盖文字" % len(kept))
    return list(boxes) + kept, len(kept)


def red_seal_recovered() -> int:
    """累计红章区恢复的遮盖文字框数（每次批处理开始时 reset）。"""
    return _RECOVERED_TOTAL


def reset_red_seal() -> None:
    """清零红章恢复计数（每次批处理开始时调用）。"""
    global _RECOVERED_TOTAL
    with _RECOVERED_LOCK:
        _RECOVERED_TOTAL = 0


def word_boxes(image, logger=None):
    """
    返回 (box, text, score) 列表。优先用 result（标准 [box,text,score] 结构）；
    仅当 result 为空且 word_result 可解析时才回退到 word_result。
    大图按 MAX_OCR_SIDE / MAX_OCR_PIXELS 预算降采样后推理，
    框坐标按还原倍率映射回原图，涂黑位置保持不变。
    J-0259：红章页做第二遍红通道推理，增量恢复章下遮盖文字（无红页零变化）。
    """
    get_engine(logger)
    result, word_result, inv = _infer_with_budget(image, logger)
    boxes = _rescale_boxes(_repair_boxes(_parse_boxes(result)), inv)
    if not boxes and word_result is not None:
        boxes = _rescale_boxes(_repair_boxes(_parse_boxes(word_result)), inv)
    # J-0063：deskew 旋转回原图坐标系（涂黑在原图上做，坐标系必须一致）
    boxes = _unrotate_boxes(boxes, image)
    # r115：文本型水印剔除（斜向重复文本），防假实体；无水印页零作用。
    # 必须先于红章恢复执行：主通道框的去留与改动前完全一致（恢复框不参与
    # 水印判定，不改变 mainstream 计数），恢复只做纯增量。
    boxes, _dropped = filter_watermark_boxes(boxes)
    # J-0259：红章遮盖文字恢复（红通道第二遍，增量合并）
    boxes, _recovered = _recover_red_seal_boxes(boxes, image, logger)
    return boxes
