"""任务编排：把「一个文件」变成「一组可下载的结果」。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps

from .config import Settings
from .engine import OCREngine, prepare_image
from .export import DocResult, PageResult, save_all
from .layout import page_text
from .table import detect_tables
from .pdf_io import PageImage, render_pdf

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif", ".jfif"}
PDF_SUFFIXES = {".pdf"}

ProgressFn = Callable[[int, int, str], None]


def is_pdf(path: str | Path) -> bool:
    return Path(path).suffix.lower() in PDF_SUFFIXES


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_SUFFIXES


def process_file(
    path: str | Path,
    settings: Settings,
    out_dir: str | Path | None = None,
    progress: ProgressFn | None = None,
) -> tuple[DocResult, dict[str, str]]:
    """识别单个文件并按设置导出，返回 (结果对象, 导出文件表)。"""
    path = Path(path)
    engine = OCREngine.get(settings)
    started = time.time()

    if is_pdf(path):
        total = _pdf_pages(path)
        pages: list[PageResult] = []
        for page_image in render_pdf(path, settings.dpi):
            page = _ocr_page(engine, page_image.index, page_image.image, page_image.dpi)
            pages.append(page)
            if progress:
                progress(page.index + 1, total, f"正在识别第 {page.index + 1}/{total} 页")
    elif is_image(path):
        with Image.open(path) as raw:
            image = ImageOps.exif_transpose(raw).convert("RGB")
        page = _ocr_page(engine, 0, image, 200)
        pages = [page]
        if progress:
            progress(1, 1, "识别完成")
    else:
        raise ValueError(f"不支持的文件类型：{path.suffix or path.name}")

    doc = DocResult(
        source=path.name,
        kind="pdf" if is_pdf(path) else "image",
        pages=pages,
        settings=settings.describe(),
        elapse=time.time() - started,
    )
    files: dict[str, str] = {}
    if out_dir is not None:
        files = save_all(doc, out_dir, settings)
    return doc, files


def _ocr_page(engine: OCREngine, index: int, image: Image.Image, dpi: int) -> PageResult:
    prepared = prepare_image(image)
    t0 = time.time()
    boxes = engine.recognize(prepared)
    try:
        tables = detect_tables(
            boxes, prepared.width, prepared.height, image=prepared,
            guess_merges=engine.settings.guess_merges,
        )
    except Exception:  # 表格重建失败不应拖垮整页识别
        tables = []
    text = page_text(boxes, prepared.width, tables)
    return PageResult(
        index=index,
        image=prepared,
        boxes=boxes,
        dpi=dpi,
        text=text,
        elapse=time.time() - t0,
        tables=tables,
    )


def _pdf_pages(path: Path) -> int:
    from .pdf_io import pdf_page_count

    try:
        return pdf_page_count(path)
    except Exception:
        return 0


def preview_jpeg(page: PageResult, max_width: int = 1400, quality: int = 82) -> bytes:
    """给前端用的缩略图（长边受限），避免把整张扫描件塞给浏览器。"""
    img = page.image
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, max(1, int(img.height * ratio))), Image.LANCZOS)
    import io

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()