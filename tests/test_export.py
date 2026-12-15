"""导出与双层 PDF 的测试：不跑模型，用构造的页面数据。"""

import io
import json

from PIL import Image
from pypdf import PdfReader

from ocrstudio.engine import TextBox
from ocrstudio.export import DocResult, PageResult, to_html, to_json, to_svg, to_text
from ocrstudio.pdf_io import write_searchable_pdf


def make_page(text="第一行", score=0.98):
    image = Image.new("RGB", (600, 200), "white")
    boxes = [TextBox(quad=[(50, 40), (550, 40), (550, 80), (50, 80)], text=text, score=score)]
    return PageResult(index=0, image=image, boxes=boxes, dpi=200, text=text)


def make_doc():
    page = make_page("合同编号 A-2026-001")
    return DocResult(source="demo.pdf", kind="pdf", pages=[page], settings={"mode": "auto"})


def test_text_and_json_export():
    doc = make_doc()
    assert "合同编号" in to_text(doc)
    payload = json.loads(to_json(doc))
    assert payload["pages"][0]["lines"][0]["text"] == "合同编号 A-2026-001"
    assert payload["pages"][0]["lines"][0]["score"] == 0.98


def test_svg_contains_image_and_selectable_text():
    svg = to_svg(make_page())
    assert svg.startswith("<?xml")
    assert "data:image/jpeg;base64," in svg
    assert "<text" in svg
    assert 'fill="transparent"' in svg


def test_html_is_single_file_with_copy_button():
    html = to_html(make_doc())
    assert "data:image/jpeg;base64," in html
    assert "复制全文" in html
    assert "<span class=\"t\"" in html


def test_searchable_pdf_has_extractable_text():
    doc = make_doc()
    buf = io.BytesIO()
    write_searchable_pdf(doc.pages, buf)  # Path 或文件对象都支持
    data = buf.getvalue()
    assert data.startswith(b"%PDF")
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 1
    extracted = reader.pages[0].extract_text()
    assert "2026" in extracted or "合同" in extracted