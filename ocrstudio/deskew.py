"""自动纠偏：把拍歪的纸摆正。

手写笔记最容易踩的坑不是字丑，而是**拍歪了**：页面只歪 3°~4°，行基线就和检测/识别
训练时的水平分布对不上，识别率断崖式下滑（实测 1% → 20%~40%）。而且倾斜往往不能被
"放大倍数"救回来——它不是分辨率问题。

做法（两遍识别，检测到倾斜才多花一遍的时间）：

1. 第一遍照常识别，拿到每行文本框的四边形；
2. 每个框取长边的方向角，按框宽加权取中位数 → 页面倾角 `tilt`（对横线本、拍歪、
   弯页都稳，不像投影法会被桌面/书脊/邻页带偏）；
3. `|tilt|` 超过阈值才把整页旋转 `-tilt`（四周补白，不裁内容），再识别一遍；
4. 用新结果；若旋转后文本框数骤减（说明估错了），回退到旋转前的结果。

倾角在 3° 以内时 rANSAC/霍夫之类的方法误差大，这里的"框方向中位数"直接由文字行本身给出，
实测把 ±2°~±12° 的倾斜全部拉回到 <0.3°，字符错误率回到水平扫描的水平。
"""

from __future__ import annotations

import math
from typing import Callable, Iterable

from PIL import Image

# 小于这个角度认为已经摆正，不做旋转（避免无谓的重采样和第二遍识别）
MIN_TILT = 0.8
# 最多纠偏几轮（正常一轮后残角 < 0.3°，第二轮只是兜底）
MAX_ROUNDS = 2
# 文本框少于这个数时不纠偏（只有一个框时没有"多数意见"可言）
MIN_BOXES = 2
# 旋转后文本框数低于原来的这个比例 → 视为估错方向，回退
MIN_KEEP_RATIO = 0.6


def quad_long_edge(quad: Iterable) -> tuple[float, float, float, float, float]:
    """返回四边形最长边的 (长度, x0, y0, x1, y1)，并保证 x0 <= x1（从左到右）。"""
    pts = [(float(p[0]), float(p[1])) for p in quad]
    n = len(pts)
    best = None
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        length = math.hypot(x1 - x0, y1 - y0)
        if best is None or length > best[0]:
            best = (length, x0, y0, x1, y1)
    length, x0, y0, x1, y1 = best
    if x1 < x0:
        x0, y0, x1, y1 = x1, y1, x0, y0
    return length, x0, y0, x1, y1


def box_tilt(boxes) -> float:
    """由文本框估计页面倾角（度）。

    约定与 `PIL.Image.rotate` 一致：逆时针倾斜为正，纠偏时应 `rotate(-tilt)`。
    按框宽度加权取中位数：长行权重高，个别竖排/歪框/噪声框不影响结果。
    """
    items: list[tuple[float, float]] = []
    for box in boxes:
        quad = getattr(box, "quad", None)
        if not quad or len(quad) < 4:
            continue
        length, x0, y0, x1, y1 = quad_long_edge(quad)
        if length < 8:
            continue
        dx = x1 - x0
        if dx <= 1e-6:
            continue
        # 屏幕坐标 y 向下：-(y1-y0) 换回数学坐标的"向上为正"
        angle = math.degrees(math.atan2(-(y1 - y0), dx))
        if abs(angle) > 45:  # 竖排文字或异常框不参与
            continue
        items.append((angle, length))
    if not items:
        return 0.0
    items.sort()
    total = sum(w for _, w in items)
    acc = 0.0
    for angle, weight in items:
        acc += weight
        if acc >= total / 2:
            return float(angle)
    return 0.0


def rotate_image(image: Image.Image, angle: float) -> Image.Image:
    """逆时针旋转 angle 度（负数为顺时针），画布随内容扩大、空白处补白，不裁掉页面边缘。"""
    return image.rotate(
        angle, resample=Image.BICUBIC, expand=True, fillcolor=(255, 255, 255)
    )


def _rotate_affine(in_size: tuple[int, int], out_size: tuple[int, int], angle: float):
    """复刻 PIL `Image.rotate(angle, expand=True)` 的「输出坐标 → 输入坐标」仿射矩阵。

    PIL 内部做的就是这件事（见 Pillow 源码 Image.rotate），这里把同一个矩阵算出来，
    用于把旋转后图上的文本框坐标精确映射回旋转前；否则没法在不裁剪的原图上标注文字。
    返回 (a, b, c, d, e, f)：x_in = a*x_out + b*y_out + c，y_in = d*x_out + e*y_out + f。
    """
    w, h = float(in_size[0]), float(in_size[1])
    rad = -math.radians(angle % 360.0)
    a, b = round(math.cos(rad), 15), round(math.sin(rad), 15)
    d, e = round(-math.sin(rad), 15), round(math.cos(rad), 15)
    cx, cy = w / 2.0, h / 2.0
    c = a * (-cx) + b * (-cy) + cx
    f = d * (-cx) + e * (-cy) + cy
    if out_size and (out_size[0] != in_size[0] or out_size[1] != in_size[1]):
        dx = -(out_size[0] - w) / 2.0
        dy = -(out_size[1] - h) / 2.0
        c = a * dx + b * dy + c
        f = d * dx + e * dy + f
    return a, b, c, d, e, f


def rotate_point_inverse(point, in_size, out_size, angle):
    """把旋转后图上的点映射回旋转前的图（rotate_point_forward 的逆）。"""
    a, b, c, d, e, f = _rotate_affine(in_size, out_size, angle)
    x, y = float(point[0]), float(point[1])
    return a * x + b * y + c, d * x + e * y + f


def rotate_point_forward(point, in_size, out_size, angle):
    """把旋转前图上的点映射到旋转后的图（与 rotate_image 的几何一致）。"""
    a, b, c, d, e, f = _rotate_affine(in_size, out_size, angle)
    x, y = float(point[0]), float(point[1])
    dx, dy = x - c, y - f
    # [a b; d e] 是正交旋转矩阵，逆等于转置
    return a * dx + d * dy, b * dx + e * dy


def deskew(
    image: Image.Image,
    boxes: list,
    recognize: Callable[[Image.Image], list],
    *,
    min_tilt: float = MIN_TILT,
    max_rounds: int = MAX_ROUNDS,
    return_transforms: bool = False,
):
    """检测倾斜并纠偏。

    参数
    ----
    image / boxes : 第一遍识别的图片与文本框
    recognize     : 识别函数（输入图片，返回文本框列表），纠偏后会用旋转图再调一遍
    return_transforms : 为 True 时额外返回每轮旋转记录 [{"in_size", "out_size", "angle"}]，
                        供调用方把框坐标映射回未旋转/未裁剪的原图

    返回 (图片, 文本框, 实际纠正角度[, 旋转记录])。未纠偏时原样返回，纠正角度为 0.0。
    """
    total = 0.0
    rotations: list[dict] = []
    for _ in range(max_rounds):
        if len(boxes) < MIN_BOXES:
            break
        tilt = box_tilt(boxes)
        if abs(tilt) < min_tilt:
            break
        angle = -tilt
        in_size = image.size
        rotated = rotate_image(image, angle)
        new_boxes = recognize(rotated)
        if len(new_boxes) < max(1, int(len(boxes) * MIN_KEEP_RATIO)):
            break  # 转完反而丢了一堆框：估计错了，保留原结果
        rotations.append({"in_size": in_size, "out_size": rotated.size, "angle": angle})
        image, boxes = rotated, new_boxes
        total += angle
    if return_transforms:
        return image, boxes, total, rotations
    return image, boxes, total
