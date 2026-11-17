"""疑似红色印章区域检测（r92 P1）。

设计边界（核实后收敛）：
  * **只检测 + 计数提示，绝不改动图像**。是否隐去由人工决定——自动遮挡
    公章会破坏案卷可用性，且制度只要求「应当隐去」而非「自动隐去」。
  * **不做人脸检测**。r91 核实确认本机 cv2 5.0.0 的 cv2/data/ 目录为
    0 个 haarcascade XML，venv 与交付目录版均无级联文件；要检测人脸必须
    另附模型资产，与「完全脱网轻量目录版」冲突，故改为报告静态提示。
  * 零新增第三方依赖：只用随包的 OpenCV + numpy + Pillow。
  * 纯颜色阈值，会有误报（红色标题、红章外的红色印刷、手写红字），
    因此结果只作为「请人工核对」的计数，不作为脱敏命中。

注意：这是启发式检测，不是印章识别模型；不承诺准确率。

r337（提示增强）：保持「只提示不涂黑」红线不变，给计数加**疑似度分级**——
用形态学开运算去小块噪点降误报，用轮廓圆度（4πA/P²，正圆≈1、方形≈0.79）
把候选分为「高/中/低」。仍只写报告备注、绝不改图，不新增依赖（仅 cv2/numpy）。
"""

from __future__ import annotations

import math
from typing import List, Tuple

# 检测前把最长边压到该像素以内，避免大图为 HSV 转换额外吃 3 倍内存。
_MAX_SIDE = 1600


def _candidates(img) -> "List[Tuple[Tuple[int, int, int, int], float]]":
    """内部：返回 (外接框, 圆度) 候选，坐标为原图尺度。

    圆度 = 4π·面积 / 周长²：正圆≈1、正方形≈0.79、细长条趋近 0。
    闭运算连接断开的印泥笔画，开运算去掉小块红色噪点（r337 降误报）。
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    if h == 0 or w == 0:
        return []
    scale = min(1.0, _MAX_SIDE / float(max(h, w)))
    small = cv2.resize(arr, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA) if scale < 1.0 else arr

    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    # 红色在 HSV 色相环跨 0/180 边界，取两段并集。
    low_red = cv2.inRange(hsv, (0, 70, 50), (12, 255, 255))
    high_red = cv2.inRange(hsv, (168, 70, 50), (180, 255, 255))
    mask = cv2.bitwise_or(low_red, high_red)
    kernel = np.ones((5, 5), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    # r337：开运算去掉面积很小的红色噪点（红点/小字角），降误报。
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

    # OpenCV 4/5 返回 (contours, hierarchy)；取倒数第二项兼容旧版三返回值。
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                cv2.CHAIN_APPROX_SIMPLE)[-2]
    sh, sw = mask.shape[:2]
    min_area = max(150.0, sh * sw * 0.0004)
    max_area = sh * sw * 0.35

    out: List[Tuple[Tuple[int, int, int, int], float]] = []
    for contour in contours or []:
        area = float(cv2.contourArea(contour))
        if area < min_area or area > max_area:
            continue
        x, y, bw, bh = cv2.boundingRect(contour)
        ratio = bw / float(max(1, bh))
        # 印章多为圆形 / 方形 / 椭圆，长条红线（表格线、下划线）不算。
        if not 0.45 <= ratio <= 2.2:
            continue
        peri = float(cv2.arcLength(contour, True))
        circularity = (4.0 * math.pi * area / (peri * peri)) if peri > 0 else 0.0
        out.append((
            (int(x / scale), int(y / scale),
             int((x + bw) / scale), int((y + bh) / scale)),
            min(1.0, circularity),
        ))
    return out


def detect_red_seals(img) -> List[Tuple[int, int, int, int]]:
    """返回疑似红色印章的外接框列表 (x0, y0, x1, y1)，失败返回空表。

    img 为 PIL.Image；坐标系与输入图一致（缩放检测后按比例还原）。
    保留旧签名供既有调用/测试使用；疑似度分级见 detect_red_seals_graded。
    """
    return [box for box, _ in _candidates(img)]


def detect_red_seals_graded(img) -> "List[Tuple[Tuple[int, int, int, int], str, float]]":
    """r337：返回 (外接框, 疑似度档, 圆度) 列表，只提示不改图。

    疑似度按圆度分档：高（≥0.72，近圆/方）、中（≥0.45）、低（<0.45）。
    OpenCV 不可用时返回空表（与旧函数同口径，绝不阻断脱敏主流程）。
    """
    out = []
    for box, circ in _candidates(img):
        if circ >= 0.72:
            grade = "高"
        elif circ >= 0.45:
            grade = "中"
        else:
            grade = "低"
        out.append((box, grade, circ))
    return out
