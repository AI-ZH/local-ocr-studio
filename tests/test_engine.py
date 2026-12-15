"""端到端冒烟测试：真的跑一次 OCR（需要已安装 rapidocr 与其自带模型）。

没装依赖时自动跳过，保证 CI 在精简环境下也能通过。
"""

import importlib.util

import pytest
from PIL import Image, ImageDraw, ImageFont

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("rapidocr") is None, reason="未安装 rapidocr"
)


def make_text_image(text="INVOICE 2026 TOTAL 1234"):
    image = Image.new("RGB", (900, 260), "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 48
        )
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 90), text, fill="black", font=font)
    return image


def test_engine_reads_printed_text():
    from ocrstudio.config import Settings
    from ocrstudio.engine import OCREngine

    engine = OCREngine.get(Settings(mode="print"))
    boxes = engine.recognize(make_text_image())
    text = " ".join(b.text for b in boxes).upper()
    assert boxes, "应至少检测到一行文本"
    assert "INVOICE" in text or "2026" in text


def test_pipeline_writes_expected_outputs(tmp_path):
    from ocrstudio.config import Settings
    from ocrstudio.pipeline import process_file

    src = tmp_path / "sample.png"
    make_text_image().save(src)

    settings = Settings(mode="print", export_pdf=True, export_svg=True, export_html=True)
    doc, outputs = process_file(src, settings, tmp_path / "out")

    assert doc.page_count == 1
    assert doc.box_count >= 1
    assert {"txt", "md", "json", "pdf", "html"} <= set(outputs)
    assert (tmp_path / "out" / "ocr_searchable.pdf").stat().st_size > 1000
    assert "INVOICE" in (tmp_path / "out" / "ocr.txt").read_text(encoding="utf-8").upper()