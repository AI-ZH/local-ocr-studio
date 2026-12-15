"""表格重建、Excel 导出与"表格不再被分栏打散"的单元测试（不依赖模型）。"""

import openpyxl

from ocrstudio.engine import TextBox
from ocrstudio.layout import page_text
from ocrstudio.table import Table, detect_tables, write_xlsx


def box(x0, y0, x1, y1, text, score=0.99):
    return TextBox(quad=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text=text, score=score)


def make_table_boxes():
    """3 列 3 行、列间隙很大的表（模拟"金额"列离得很远）。"""
    texts = [
        ["序号", "名称", "金额"],
        ["1", "扫描枪", "15,360"],
        ["2", "高拍仪", "12,900"],
    ]
    cols = [(40, 120), (200, 420), (700, 860)]  # 第 2、3 列之间有 280px 大间隙
    boxes = []
    for r, row in enumerate(texts):
        y = 100 + r * 50
        for c, text in enumerate(row):
            x0, x1 = cols[c]
            boxes.append(box(x0, y, x1, y + 38, text))
    return boxes


def test_detect_tables_rebuilds_grid():
    tables = detect_tables(make_table_boxes(), 1000, 800)
    assert len(tables) == 1
    assert tables[0].rows[0] == ["序号", "名称", "金额"]
    assert tables[0].rows[2][2] == "12,900"


def test_page_text_keeps_table_rows_intact():
    boxes = make_table_boxes()
    tables = detect_tables(boxes, 1000, 800)
    text = page_text(boxes, 1000, tables)
    # 每行应该在一行里，列之间用制表符，而不是被拆成"左半 + 右半"
    assert "序号\t名称\t金额" in text
    assert "2\t高拍仪\t12,900" in text
    assert text.count("\n") <= 4


def test_page_text_without_tables_is_unchanged():
    boxes = [box(40, 100 + i * 60, 900, 140 + i * 60, f"第{i}段正文内容") for i in range(3)]
    assert page_text(boxes, 1000) == page_text(boxes, 1000, [])


def test_write_xlsx_roundtrip(tmp_path):
    table = Table(rows=[["序号", "名称"], ["1", "扫描枪"]], x0=10, y0=20, x1=300, y1=200)
    path = tmp_path / "t.xlsx"
    write_xlsx([table], path)
    ws = openpyxl.load_workbook(path).active
    assert ws["A1"].value == "序号"
    assert ws["B2"].value == "扫描枪"
    assert ws["A1"].font.bold is True
    assert ws.freeze_panes == "A2"
