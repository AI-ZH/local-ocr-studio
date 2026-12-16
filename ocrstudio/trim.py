"""自动裁掉大面积白边：小内容放在大页面里时，先裁到内容区域再识别。

背景：微信里"图片转 PDF"会把一张 469×392 的截图放在 A4 纸的一个小区块里——
整页渲染出来是 1819×2573 像素，真正的墨迹只有 280×99。OCR 检测模型会把长边缩到
`limit_side_len`（默认 800）再算，正文被缩成几个像素高，一行都检测不到。
裁到内容包围盒（四周留一点白边）后，文字回到模型熟悉的尺度，同一个模型直接识别成功。

只在**内容包围盒面积不足整页 25%** 时才裁，正常文档（内容占大半页）原样不动；
整页空白、整页照片（墨迹铺满）都不会触发。
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from PIL import Image, ImageOps

# 内容包围盒面积 ÷ 整页面积 低于该比例才裁
MIN_AREA_RATIO = 0.25
# 裁切后四周留白：长边的一定比例，且不少于 MIN_PAD 像素。
# 实测留白太窄（0.03 / 16px）会把单行截图裁得过于贴边，检测框把整行拆碎、丢词
# （"COMMON STEM ONE" 只剩 "COMMON"）；0.08 / 24px 能完整认出，再大反而变差。
PAD_RATIO = 0.08
MIN_PAD = 24


def otsu_threshold(gray: np.ndarray) -> int:
    """Otsu 自适应阈值（纯 numpy，不引 opencv）：白底黑字页面会落在墨迹与纸底之间。"""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = float(gray.size)
    sum_total = float((np.arange(256, dtype=np.float64) * hist).sum())
    w_back = 0.0
    sum_back = 0.0
    best_t = 127
    best_var = -1.0
    for t in range(256):
        w_back += hist[t]
        if w_back <= 0:
            continue
        w_fore = total - w_back
        if w_fore <= 0:
            break
        sum_back += t * hist[t]
        m_back = sum_back / w_back
        m_fore = (sum_total - sum_back) / w_fore
        var = w_back * w_fore * (m_back - m_fore) ** 2
        if var > best_var:
            best_var = var
            best_t = t
    return int(best_t)


def content_bbox(
    image: Image.Image,
    *,
    min_area_ratio: float = MIN_AREA_RATIO,
    pad_ratio: float = PAD_RATIO,
    min_pad: int = MIN_PAD,
) -> Optional[tuple[int, int, int, int]]:
    """计算"墨迹"包围盒（含留白）。

    返回 (x0, y0, x1, y1)；不需要裁切（内容铺满页面、整页空白）时返回 None。
    """
    gray = np.asarray(ImageOps.grayscale(image))
    if gray.ndim != 2 or gray.size == 0:
        return None
    h, w = gray.shape
    thr = otsu_threshold(gray)
    ink = gray <= thr
    if not ink.any():
        return None
    rows = np.flatnonzero(ink.any(axis=1))
    cols = np.flatnonzero(ink.any(axis=0))
    y0, y1 = int(rows[0]), int(rows[-1]) + 1
    x0, x1 = int(cols[0]), int(cols[-1]) + 1
    bw, bh = x1 - x0, y1 - y0
    if (bw * bh) / float(w * h) >= min_area_ratio:
        return None
    pad = max(min_pad, int(pad_ratio * max(bw, bh)))
    return (
        max(0, x0 - pad),
        max(0, y0 - pad),
        min(w, x1 + pad),
        min(h, y1 + pad),
    )


def trim_margins_with_box(image: Image.Image, **kwargs) -> tuple[Image.Image, Optional[tuple[int, int, int, int]]]:
    """返回 (裁剪后的识别图, 裁剪框 (x0, y0, x1, y1))；不裁时裁剪框为 None。

    裁剪框是原图坐标系里的位置，调用方可以用它把识别框坐标平移回原图。
    """
    box = content_bbox(image, **kwargs)
    if box is None:
        return image, None
    return image.crop(box), box


def trim_margins(image: Image.Image, **kwargs) -> Image.Image:
    """大面积白边的裁剪版图片；不需要裁时返回原图对象。"""
    return trim_margins_with_box(image, **kwargs)[0]