"""PDF 输入渲染 + 双层（图像 + 隐形文字层）PDF 生成。

选型说明：
* 渲染用 pypdfium2（Apache-2.0 / BSD-3），不引入 AGPL 的 PyMuPDF；
* 生成用 reportlab（BSD）+ pypdf（BSD），保证整个项目可以被宽松协议分发。
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from PIL import Image

_FONT_CACHE: dict[str, tuple[str, str]] = {}


@dataclass
class PageImage:
    index: int
    image: Image.Image          # 渲染后的页面图（RGB）
    dpi: int

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height


# ---------------------------------------------------------------------- #
# 读 PDF
# ---------------------------------------------------------------------- #
def render_pdf(path: str | Path, dpi: int = 220, password: str | None = None) -> Iterator[PageImage]:
    """把 PDF 逐页渲染为 PIL 图像（按需产出，避免整本进内存）。"""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path), password=password)
    try:
        scale = dpi / 72.0
        for i in range(len(pdf)):
            page = pdf[i]
            bitmap = page.render(scale=scale, rotation=0)
            pil = bitmap.to_pil()
            yield PageImage(index=i, image=pil.convert("RGB"), dpi=dpi)
            page.close()
    finally:
        pdf.close()


def pdf_page_count(path: str | Path, password: str | None = None) -> int:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path), password=password)
    try:
        return len(pdf)
    finally:
        pdf.close()


# ---------------------------------------------------------------------- #
# 中文字体：优先嵌入系统 TrueType 中文字体，找不到则退回 PDF 内置 CID 字体
# ---------------------------------------------------------------------- #
_FONT_CANDIDATES = [
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simsun.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    # macOS
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    # Linux（需同时覆盖中文与 ASCII，否则数字/字母会丢字）
    "/usr/share/fonts/truetype/arphic-gbsn00lp/gbsn00lp.ttf",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
]

# 文字层至少需要的字形：数字、拉丁字母、汉字
_PROBE_CHARS = "0Aa中"


def _covers(font_name: str) -> bool:
    from reportlab.pdfbase import pdfmetrics

    try:
        face = pdfmetrics.getFont(font_name).face
        table = getattr(face, "charToGlyph", None)
        if table is None:
            return True
        return all(ord(ch) in table for ch in _PROBE_CHARS)
    except Exception:
        return True


def _register_font() -> tuple[str, str]:
    """返回 (reportlab 字体名, 字体来源说明)。找不到可用字体时使用 CID 字体。"""
    cached = _FONT_CACHE.get("pdf")
    if cached:
        return cached

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    env_font = os.environ.get("OCRSTUDIO_PDF_FONT")
    candidates = ([env_font] if env_font else []) + _FONT_CANDIDATES
    for path in candidates:
        if not path or not Path(path).exists():
            continue
        for sub in (0, 1, 2):
            try:
                name = f"OCRStudioCJK{sub}"
                pdfmetrics.registerFont(TTFont(name, path, subfontIndex=sub))
                if not _covers(name):
                    continue
                result = (name, f"embedded:{path}#{sub}")
                _FONT_CACHE["pdf"] = result
                return result
            except Exception:
                continue

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    result = ("STSong-Light", "cid:STSong-Light")
    _FONT_CACHE["pdf"] = result
    return result


# ---------------------------------------------------------------------- #
# 写双层 PDF
# ---------------------------------------------------------------------- #
def write_searchable_pdf(pages, out_path: str | Path, metadata: dict | None = None) -> Path:
    """pages: 可迭代对象，元素需含 .image / .dpi / .boxes（TextLine 列表）。"""
    from pypdf import PdfWriter
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfgen import canvas

    font_name, font_note = _register_font()
    is_path = isinstance(out_path, (str, Path))
    target = Path(out_path) if is_path else None
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()

    first = True
    c = None
    for page in pages:
        img: Image.Image = page.image
        dpi = int(getattr(page, "dpi", 200) or 200)
        w_pt = img.width * 72.0 / dpi
        h_pt = img.height * 72.0 / dpi
        if first:
            c = canvas.Canvas(buffer, pagesize=(w_pt, h_pt), pageCompression=1)
            if metadata:
                c.setTitle(str(metadata.get("title", "")))
                c.setAuthor(str(metadata.get("author", "Local OCR Studio")))
                c.setSubject(str(metadata.get("subject", "")))
                c.setCreator("Local OCR Studio")
            first = False
        else:
            c.setPageSize((w_pt, h_pt))

        # 图像层：JPEG 压缩，控制文件体积
        jpeg = io.BytesIO()
        img.save(jpeg, format="JPEG", quality=90, optimize=True)
        jpeg.seek(0)
        c.drawImage(ImageReader(jpeg), 0, 0, width=w_pt, height=h_pt, preserveAspectRatio=False)

        # 文字层：不可见（render mode 3），可选中/可搜索/可复制
        scale = w_pt / max(1, img.width)
        for box in getattr(page, "boxes", []) or []:
            text = (box.text or "").strip()
            if not text:
                continue
            size = max(4.0, box.height * scale * 0.86)
            x = box.x0 * scale
            # PDF 坐标原点在左下角；用框底作为基线略上移，保证选中区域贴合
            y = h_pt - box.y1 * scale + box.height * scale * 0.16
            target_w = max(0.5, box.width * scale)
            try:
                natural = pdfmetrics.stringWidth(text, font_name, size)
            except Exception:
                natural = 0.0
            hscale = 100.0
            if natural > 1.0 and target_w > 1.0:
                ratio = (target_w / natural) * 100.0
                hscale = max(50.0, min(200.0, ratio))
            text_obj = c.beginText(x, y)
            text_obj.setFont(font_name, size)
            text_obj.setTextRenderMode(3)
            try:
                text_obj.setHorizScale(hscale)
            except Exception:
                pass
            text_obj.textOut(text)
            c.drawText(text_obj)

        c.showPage()

    if first:  # 没有任何页面
        c = canvas.Canvas(buffer, pagesize=(595, 842))
        c.showPage()
    c.save()
    buffer.seek(0)

    # 用 pypdf 兜底修复结构，并写入元数据
    writer = PdfWriter(clone_from=io.BytesIO(buffer.getvalue()))
    if metadata:
        writer.add_metadata({
            "/Title": str(metadata.get("title", "")),
            "/Producer": "Local OCR Studio",
            "/Creator": "Local OCR Studio",
        })
    if target is not None:
        with open(target, "wb") as fh:
            writer.write(fh)
        return target

    # 也支持传入文件对象（测试或内存导出场景）
    writer.write(out_path)
    return out_path