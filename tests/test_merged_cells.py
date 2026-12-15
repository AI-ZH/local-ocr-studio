"""合并单元格识别的单元测试（不依赖模型）。"""

import openpyxl

from ocrstudio.engine import TextBox
from ocrstudio.table import detect_tables, write_xlsx

COLS = [(40, 120), (140, 220), (240, 320), (340, 420)]
ROWS = [(100, 138), (150, 188), (200, 238)]


def box(x0, y0, x1, y1, text, score=0.99):
    return TextBox(quad=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text=text, score=score)


def cell(row, col, text):
    y0, y1 = ROWS[row]
    x0, x1 = COLS[col]
    return box(x0, y0, x1, y1, text)


def test_header_cell_spanning_two_columns_is_merged():
    boxes = [
        cell(0, 0, "序号"),
        cell(0, 1, "名称"),
        box(240, 100, 420, 138, "金额"),     # 表头合并：跨 3、4 两列
        cell(1, 0, "1"), cell(1, 1, "扫描枪"), cell(1, 2, "100"), cell(1, 3, "200"),
        cell(2, 0, "2"), cell(2, 1, "高拍仪"), cell(2, 2, "50"), cell(2, 3, "80"),
    ]
    tables = detect_tables(boxes, 1000, 800)
    assert len(tables) == 1
    t = tables[0]
    assert t.n_cols == 4
    assert (1, 3, 1, 2) in t.merges
    assert t.rows[0][2] == "金额"
    assert t.rows[0][3] == ""


def test_vertically_merged_cell():
    boxes = [
        cell(0, 0, "序号"), cell(0, 1, "设备"), cell(0, 2, "金额"), cell(0, 3, "备注"),
        cell(1, 0, "1"), box(140, 150, 220, 238, "耗材类"), cell(1, 2, "100"), cell(1, 3, "a"),
        cell(2, 0, "2"),                            cell(2, 2, "50"),  cell(2, 3, "b"),
    ]
    tables = detect_tables(boxes, 1000, 800)
    assert len(tables) == 1
    t = tables[0]
    assert any(m[2] >= 2 for m in t.merges), t.merges


def test_plain_table_has_no_merges():
    boxes = [
        cell(0, 0, "序号"), cell(0, 1, "名称"), cell(0, 2, "数量"), cell(0, 3, "金额"),
        cell(1, 0, "1"), cell(1, 1, "扫描枪"), cell(1, 2, "12"), cell(1, 3, "15,360"),
        cell(2, 0, "2"), cell(2, 1, "高拍仪"), cell(2, 2, "6"), cell(2, 3, "12,900"),
    ]
    tables = detect_tables(boxes, 1000, 800)
    assert len(tables) == 1
    assert tables[0].merges == []


def test_write_xlsx_applies_merges(tmp_path):
    from ocrstudio.table import Table

    t = Table(
        rows=[["序号", "名称", "金额", ""], ["1", "扫描枪", "100", "200"]],
        x0=40, y0=100, x1=420, y1=200,
        cols=COLS,
        merges=[(1, 3, 1, 2)],
    )
    path = tmp_path / "m.xlsx"
    write_xlsx([t], path)
    ws = openpyxl.load_workbook(path).active
    assert "C1:D1" in {str(r) for r in ws.merged_cells.ranges}
    assert ws["C1"].value == "金额"


# ---------------------------------------------------------------------- #
# 有框线的表：直接读网格线（能还原真正的合并单元格）
# ---------------------------------------------------------------------- #
YS = [100, 160, 220, 280]
XS = [60, 200, 340, 480]


def _grid_image(cuts=(), size=(600, 800)):
    """画一张 3x3 的框线表；cuts 里给 (x0, y0, x1, y1) 用于抹掉线段（模拟合并）。"""
    from PIL import Image, ImageDraw

    img = Image.new("L", size, 255)
    draw = ImageDraw.Draw(img)
    for y in YS:
        draw.line([(XS[0], y), (XS[-1], y)], fill=0, width=3)
    for x in XS:
        draw.line([(x, YS[0]), (x, YS[-1])], fill=0, width=3)
    for rect in cuts:
        draw.rectangle(rect, fill=255)
    return img


def test_grid_lines_recover_horizontal_merge():
    # 第 2 行、第 1/2 列之间的竖线被抹掉 => 横向合并
    img = _grid_image(cuts=[(198, 162, 202, 218)])
    boxes = [
        box(70, 110, 190, 150, "类别"),
        box(210, 110, 330, 150, "名称"),
        box(350, 110, 470, 150, "数量"),
        box(70, 170, 330, 210, "办公设备"),      # 横跨两列
        box(70, 230, 190, 270, "a"),
        box(210, 230, 330, 270, "b"),
        box(350, 230, 470, 270, "c"),
    ]
    tables = detect_tables(boxes, img.width, img.height, image=img)
    assert len(tables) == 1
    t = tables[0]
    assert (t.n_rows, t.n_cols) == (3, 3)
    assert (2, 1, 1, 2) in t.merges
    assert t.rows[1][0] == "办公设备" and t.rows[1][1] == ""
    assert t.rows[2] == ["a", "b", "c"]


def test_grid_lines_recover_vertical_merge():
    # 第 1 列、第 1/2 行之间的横线被抹掉 => 纵向合并
    img = _grid_image(cuts=[(62, 158, 198, 162)])
    boxes = [
        box(70, 110, 190, 210, "办公设备"),      # 竖跨两行
        box(210, 110, 330, 150, "高拍仪"),
        box(350, 110, 470, 150, "12"),
        box(210, 170, 330, 210, "扫描枪"),
        box(350, 170, 470, 210, "6"),
        box(70, 230, 190, 270, "x"),
        box(210, 230, 330, 270, "y"),
        box(350, 230, 470, 270, "z"),
    ]
    tables = detect_tables(boxes, img.width, img.height, image=img)
    assert len(tables) == 1
    t = tables[0]
    assert (1, 1, 2, 1) in t.merges
    assert t.rows[0][0] == "办公设备" and t.rows[1][0] == ""


# ---------------------------------------------------------------------- #
# 无框线的表：按"文字落在跨格中线上"推断（保守规则，宁可漏）
# ---------------------------------------------------------------------- #
def _borderless_boxes():
    # 列：40-120 / 160-240 / 280-360 / 420-500；表头第 3、4 列合并，文字中心在 390
    return [
        box(45, 100, 115, 138, "序号"),
        box(165, 100, 235, 138, "名称"),
        box(330, 100, 450, 138, "金额(元)"),
        box(45, 160, 115, 198, "1"),
        box(165, 160, 235, 198, "扫描枪"),
        box(285, 160, 355, 198, "1,280"),
        box(425, 160, 495, 198, "15,360"),
        box(45, 220, 115, 258, "2"),
        box(165, 220, 235, 258, "高拍仪"),
        box(285, 220, 355, 258, "2,150"),
        box(425, 220, 495, 258, "12,900"),
    ]


def test_borderless_header_span_is_recovered():
    tables = detect_tables(_borderless_boxes(), 1000, 800)
    assert len(tables) == 1
    t = tables[0]
    assert (1, 3, 1, 2) in t.merges
    assert t.rows[0][2] == "金额(元)" and t.rows[0][3] == ""
    # 数据行不能被并进去
    assert t.rows[1][2] == "1,280" and t.rows[1][3] == "15,360"


def test_borderless_normal_centered_text_is_not_merged():
    boxes = [
        box(50, 100, 130, 138, "序号"), box(150, 100, 230, 138, "名称"),
        box(250, 100, 330, 138, "数量"), box(350, 100, 430, 138, "金额"),
        box(60, 160, 120, 198, "1"), box(160, 160, 220, 198, "扫描枪"),
        box(260, 160, 320, 198, "12"), box(360, 160, 420, 198, "15360"),
    ]
    tables = detect_tables(boxes, 1000, 800)
    assert len(tables) == 1
    assert tables[0].merges == []


def test_borderless_vertical_span_is_recovered():
    rows = [(100, 138), (160, 198), (220, 258)]
    boxes = [
        box(50, 100, 130, 138, "类别"),
        box(150, 100, 230, 138, "名称"),
        box(250, 100, 330, 138, "数量"),
        # 纵向合并：文字落在第 2、3 行中间（179 + 239)/2 = 209
        box(60, 190, 120, 228, "办公设备"),
        box(160, 160, 220, 198, "扫描枪"),
        box(260, 160, 320, 198, "12"),
        box(160, 220, 220, 258, "高拍仪"),
        box(260, 220, 320, 258, "6"),
        box(60, 100, 120, 138, "类别2"),
    ]
    tables = detect_tables(boxes, 1000, 800)
    assert len(tables) == 1
    t = tables[0]
    assert (2, 1, 2, 1) in t.merges
    assert t.rows[1][0] == "办公设备" and t.rows[2][0] == ""
