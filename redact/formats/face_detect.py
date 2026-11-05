"""YuNet 人脸**疑似区域检测**（r95）。

边界（重要）
------------
* 只做「检测定位」（脸在哪），**不做身份识别**（这是谁）；不引入 SFace。
* 默认关闭。``report`` 只写报告疑似框数，``mask`` 才在输出副本上做像素级
  不可逆涂黑——框可能压在正文上，判错一次就是毁证，所以绝不默认自动打码。
* 模型随补丁/目录版分发（232,589 B，MIT），运行时**不联网下载任何东西**。
* 检测结果是「疑似」，官方 WIDER Face hard 集存在漏检，对外公示前必须人工
  逐页复核，不得把「疑似 0 处」当成「没有人脸」。
"""
from __future__ import annotations

import hashlib
import os
import sys
import threading
from typing import List, Tuple

MODEL_FILENAME = "face_detection_yunet_2023mar.onnx"
MODEL_SIZE = 232589
MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"

# 与印章检测一致：最长边压到 1600px，控制 BGR 数组与推理内存（4GB 机器）。
_MAX_SIDE = 1600
# 官方 demo 常用 0.9。这里略放宽以提高召回（漏一张脸就是肖像泄露），
# 代价是误报增多——恰好由「只提示 / 人工确认」这道流程兜住。
_SCORE_THRESHOLD = 0.7
_NMS_THRESHOLD = 0.3
_TOP_K = 5000

_lock = threading.Lock()
_detector = None

# 返回 (x0, y0, x1, y1, score)，坐标为**原图像素**。
FaceBox = Tuple[int, int, int, int, float]


class FaceDetectError(RuntimeError):
    """随包模型缺失 / 字节损坏 / 加载或推理失败。

    故意不静默降级：可选增强失败若被吞掉，用户会以为「没有人脸」。
    """


def model_path() -> str:
    """定位随包模型：源码 / 目录版 / PyInstaller frozen 三种布局。"""
    pkg_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [os.path.join(pkg_dir, "assets", MODEL_FILENAME)]
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.extend([
            os.path.join(exe_dir, "app", "redact", "assets", MODEL_FILENAME),
            os.path.join(exe_dir, "_internal", "app", "redact", "assets",
                         MODEL_FILENAME),
        ])
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FaceDetectError(
        f"随包人脸模型缺失：{MODEL_FILENAME}；请重新应用完整补丁或全量包。"
        "本工具不会联网下载模型。"
    )


def verify_asset(path: str | None = None) -> str:
    """校验随包资产逐字节一致（防补丁传输损坏 / 半包覆盖）。"""
    target = path or model_path()
    digest = hashlib.sha256()
    with open(target, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    hexdigest = digest.hexdigest()
    if hexdigest != MODEL_SHA256:
        raise FaceDetectError(
            f"人脸模型校验失败：期望 {MODEL_SHA256[:16]}…，实得 "
            f"{hexdigest[:16]}…；请重新应用完整补丁"
        )
    return hexdigest


def model_available() -> bool:
    """只读探测资产是否齐备，供报告与守护测试使用（不加载模型）。"""
    try:
        verify_asset()
        return True
    except (FaceDetectError, OSError):
        return False


def _get_detector():
    """懒加载 + 双重检查锁（pipeline 是多 worker 线程，cv2 detector 非线程安全）。"""
    global _detector
    if _detector is not None:
        return _detector
    with _lock:
        if _detector is not None:
            return _detector
        path = model_path()
        verify_asset(path)
        import cv2
        import numpy as np

        # r95 实测：OpenCV 5.0.0 的 create(model_path, ...) 在**含非 ASCII 路径**
        # 下报 "Can't read ONNX file"（目录版产品名含中文）。用 Python 读字节 +
        # buffer 重载绕开 OpenCV 的路径编码，且 Python open() 天然支持中文路径。
        with open(path, "rb") as fh:
            raw = fh.read()
        buffer_model = np.frombuffer(raw, dtype=np.uint8)
        buffer_config = np.array([], dtype=np.uint8)
        try:
            _detector = cv2.FaceDetectorYN.create(
                "onnx", buffer_model, buffer_config, (320, 320),
                _SCORE_THRESHOLD, _NMS_THRESHOLD, _TOP_K,
            )
        except cv2.error as exc:
            raise FaceDetectError(f"YuNet 模型加载失败：{exc}") from exc
        # buffer_model 持有 raw 的引用，detector 构造完成后即可释放局部；
        # 这里保留 raw 到函数结束即可，OpenCV 会自行复制权重。
    return _detector


def detect_faces(pil_img) -> List[FaceBox]:
    """在 PIL 图上检测疑似人脸，返回原图坐标的框列表。

    无人脸 / 图像过小返回空列表；组件或模型异常抛 :class:`FaceDetectError`，
    由调用方写进备注（绝不静默返回 0 处）。
    """
    import cv2
    import numpy as np
    from PIL import Image

    rgb = pil_img if pil_img.mode == "RGB" else pil_img.convert("RGB")
    orig_w, orig_h = rgb.size
    # 官方说明模型可检 10x10 ~ 300x300 像素的人脸（按训练尺度），过小的图
    # 直接跳过，避免无意义的推理开销。
    if orig_w < 10 or orig_h < 10:
        return []

    scale = min(1.0, _MAX_SIDE / float(max(orig_w, orig_h)))
    work_w = max(1, int(orig_w * scale))
    work_h = max(1, int(orig_h * scale))
    work = rgb.resize((work_w, work_h), Image.BILINEAR) if scale < 1.0 else rgb
    bgr = cv2.cvtColor(np.asarray(work), cv2.COLOR_RGB2BGR)

    detector = _get_detector()
    with _lock:
        # setInputSize 与 detect 必须成对串行，否则并发 worker 会互相改尺寸。
        detector.setInputSize((work_w, work_h))
        try:
            _retval, faces = detector.detect(bgr)
        except cv2.error as exc:
            raise FaceDetectError(f"YuNet 推理失败：{exc}") from exc

    if faces is None:
        return []
    boxes: List[FaceBox] = []
    for row in faces:
        if len(row) < 15:
            continue
        score = float(row[14])
        if score < _SCORE_THRESHOLD:
            continue
        x, y, box_w, box_h = (float(row[0]), float(row[1]),
                              float(row[2]), float(row[3]))
        x0 = max(0, int(x / scale))
        y0 = max(0, int(y / scale))
        x1 = min(orig_w, int((x + box_w) / scale))
        y1 = min(orig_h, int((y + box_h) / scale))
        if x1 > x0 and y1 > y0:
            boxes.append((x0, y0, x1, y1, score))
    return boxes


def mask_face_regions(pil_img, boxes: List[FaceBox]) -> int:
    """在输出副本上对疑似人脸框做**像素级不可逆**涂黑，返回涂黑数。

    调用方必须先把源图复制成输出副本；本函数只改传入的图像对象，不写磁盘、
    不碰源文件。与正文重叠的框会连正文一起盖掉，故只在用户显式选择
    ``face_mode == "mask"`` 时调用。
    """
    from PIL import ImageDraw

    draw = ImageDraw.Draw(pil_img)
    fill = 0 if pil_img.mode == "L" else (0, 0, 0)
    for x0, y0, x1, y1, _score in boxes:
        draw.rectangle([x0, y0, x1, y1], fill=fill)
    return len(boxes)
