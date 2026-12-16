"""任务编排：把「一个文件」变成「一组可下载的结果」。"""

from __future__ import annotations

import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps

from .config import Settings
from .deskew import deskew
from .engine import OCREngine, prepare_image
from .export import DocResult, PageResult, save_all
from .layout import page_text
from .table import detect_tables
from .pdf_io import PageImage, render_pdf
from .scheduler import Scheduler, get_scheduler
from .trim import trim_margins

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
    """识别单个文件并按设置导出，返回 (结果对象, 导出文件表)。

    页面级并发：每页作为任务丢给调度器（见 scheduler.py），多页 PDF 的页与页并行，
    多个文件同时调用 process_file 时也自动共享同一个引擎池。
    """
    path = Path(path)
    sched = get_scheduler(settings)
    started = time.time()

    if is_pdf(path):
        total = _pdf_pages(path)
        pages = _ocr_pdf(sched, path, settings, total, progress)
    elif is_image(path):
        with Image.open(path) as raw:
            image = ImageOps.exif_transpose(raw).convert("RGB")
        page = sched.submit(_ocr_page, 0, image, 200, settings).result()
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


def _ocr_pdf(
    sched: Scheduler,
    path: Path,
    settings: Settings,
    total: int,
    progress: ProgressFn | None,
) -> list[PageResult]:
    """渲染一页就派一页，最多 `workers` 页在飞（避免把整本 PDF 的图像都堆在内存里）。"""
    futures = []
    inflight: deque = deque()
    lock = threading.Lock()
    done = 0

    def _on_done(_fut) -> None:
        nonlocal done
        with lock:
            done += 1
            n = done
        if progress:
            progress(n, total, f"正在识别第 {n}/{total} 页")

    try:
        for page_image in render_pdf(path, settings.dpi):
            # 在飞（已派发但没跑完）的任务到达上限，先收一个再派下一个
            while len(inflight) >= sched.workers:
                inflight.popleft().result()
            fut = sched.submit(
                _ocr_page, page_image.index, page_image.image, page_image.dpi, settings
            )
            fut.add_done_callback(_on_done)
            inflight.append(fut)
            futures.append(fut)
        return [f.result() for f in futures]
    except Exception:
        # 某一页炸了：把还没开跑的页取消掉，别继续白算
        for fut in futures:
            fut.cancel()
        raise


def _ocr_page(
    engine: OCREngine,
    index: int,
    image: Image.Image,
    dpi: int,
    settings: Settings | None = None,
) -> PageResult:
    # 引擎可能来自共享池（复用同一组 ONNX 会话），所以按本次任务的 settings 走，不读 engine.settings
    settings = settings or engine.settings
    # 放大放在这里做（而不是引擎内部），识别框坐标才和页面图像同一尺度，导出才不会错位
    prepared = prepare_image(image, settings.upscale)
    if settings.trim_margins:
        # 内容只占大页面一小块时（如截图被放进 A4 PDF），先裁到内容包围盒再识别
        prepared = trim_margins(prepared)
    t0 = time.time()
    boxes = engine.recognize(prepared)
    skew = 0.0
    if settings.deskew:
        # 拍歪的纸先摆正再识别：多了第二遍识别，只在检测到倾斜（≥0.8°）时发生
        prepared, boxes, skew = deskew(prepared, boxes, engine.recognize)
    try:
        tables = detect_tables(
            boxes, prepared.width, prepared.height, image=prepared,
            guess_merges=settings.guess_merges,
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
        skew=skew,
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