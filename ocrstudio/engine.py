"""OCR 引擎封装：懒加载、参数预设、图像预处理、结果归一化。"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Iterable

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from .config import Settings

# 单张图片的像素上限，防止超大扫描件把内存吃满（约 1.6 亿像素 ≈ 400MB RGB）
MAX_PIXELS = 160_000_000


@dataclass
class TextBox:
    """一个文本行（四边形）与其识别结果。"""

    quad: list[tuple[float, float]]
    text: str
    score: float

    # ------------------------------------------------------------------ #
    @property
    def x0(self) -> float:
        return min(p[0] for p in self.quad)

    @property
    def y0(self) -> float:
        return min(p[1] for p in self.quad)

    @property
    def x1(self) -> float:
        return max(p[0] for p in self.quad)

    @property
    def y1(self) -> float:
        return max(p[1] for p in self.quad)

    @property
    def width(self) -> float:
        return max(1.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "score": round(float(self.score), 4),
            "box": [[round(float(x), 1), round(float(y), 1)] for x, y in self.quad],
        }


def prepare_image(image: Image.Image, upscale: float = 1.0) -> Image.Image:
    """统一转成 RGB、按 EXIF 摆正、必要时放大。"""
    img = ImageOps.exif_transpose(image)
    if img.mode != "RGB":
        img = img.convert("RGB")
    if img.width * img.height > MAX_PIXELS:
        scale = (MAX_PIXELS / (img.width * img.height)) ** 0.5
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    if upscale and abs(upscale - 1.0) > 0.01:
        img = img.resize((max(1, int(img.width * upscale)), max(1, int(img.height * upscale))), Image.LANCZOS)
    return img


def enhance_low_contrast(image: Image.Image) -> Image.Image:
    """轻度增强：用于发黄纸张、手机拍摄的低对比文档。"""
    gray = ImageOps.grayscale(image)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    gray = gray.filter(ImageFilter.UnsharpMask(radius=1.2, percent=120, threshold=3))
    return gray.convert("RGB")


def _enum_params(raw: dict) -> dict:
    """把字符串参数转成 RapidOCR 要求的枚举实例（不同版本枚举名可能变化，逐个容错）。"""
    try:
        from rapidocr import LangDet, LangRec, ModelType, OCRVersion
    except Exception:  # 老版本没有这些枚举，直接原样传入
        return raw

    out: dict[str, object] = {}
    for key, value in raw.items():
        if not (isinstance(value, str) and ("model_type" in key or "ocr_version" in key or "lang_type" in key)):
            out[key] = value
            continue
        try:
            if key.endswith("model_type"):
                out[key] = ModelType[value.upper()]
            elif key.endswith("ocr_version"):
                out[key] = OCRVersion[value.upper().replace("-", "")]
            elif key == "Det.lang_type":
                out[key] = LangDet[value.upper()]
            elif key == "Rec.lang_type":
                out[key] = LangRec[value.upper()]
            else:
                out[key] = value
        except KeyError:
            # 语言/版本不支持时退回多语种，避免整条流水线失败
            if key.endswith("lang_type") and "Rec" in key:
                try:
                    out[key] = LangRec.MULTI
                except Exception:
                    pass
            elif key.endswith("lang_type"):
                try:
                    out[key] = LangDet.MULTI
                except Exception:
                    pass
    return out


class OCREngine:
    """对 RapidOCR 的薄封装。

    模型随 pip 包一起安装（PP-OCRv6 det/rec/cls），因此**首次运行也不需要联网**。
    """

    _instances: dict[str, "OCREngine"] = {}
    _lock = threading.Lock()

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._ocr = None
        self._infer_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    @classmethod
    def get(cls, settings: Settings) -> "OCREngine":
        key = repr(sorted(settings.rapidocr_params().items(), key=lambda kv: kv[0]))
        with cls._lock:
            engine = cls._instances.get(key)
            if engine is None:
                engine = cls(settings)
                cls._instances[key] = engine
            return engine

    def warmup(self) -> None:
        self._ensure()

    def _ensure(self):
        if self._ocr is not None:
            return self._ocr
        with self._lock:
            if self._ocr is not None:
                return self._ocr
            from rapidocr import RapidOCR  # 延迟导入：加快 CLI --help 等轻量命令

            self._ocr = RapidOCR(params=_enum_params(self.settings.rapidocr_params()))
            return self._ocr

    # ------------------------------------------------------------------ #
    def recognize(self, image: Image.Image) -> list[TextBox]:
        from .config import MODE_STRONG

        # 放大已由流水线在 prepare_image 里做过（保证框坐标与页面图像同一尺度），这里不再重复放大
        img = prepare_image(image)
        if self.settings.mode == MODE_STRONG:
            img = enhance_low_contrast(img)

        ocr = self._ensure()
        with self._infer_lock:  # onnxruntime session 可并发，但避免多任务抢同一实例
            result = ocr(img)

        boxes = getattr(result, "boxes", None)
        texts = getattr(result, "txts", None) or ()
        scores = getattr(result, "scores", None) or ()
        out: list[TextBox] = []
        if boxes is None:
            return out
        for quad, text, score in zip(boxes, texts, scores):
            text = (text or "").strip()
            if not text:
                continue
            points = [(float(p[0]), float(p[1])) for p in np.asarray(quad).reshape(-1, 2)]
            out.append(TextBox(quad=points, text=text, score=float(score)))
        return out


def iterate_batches(items: Iterable, size: int):
    batch = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch