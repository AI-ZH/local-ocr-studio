"""跨页表格拼接的单元测试（不依赖模型，用假的页面对象模拟）。"""

from types import SimpleNamespace

from ocrstudio.stitch import StitchedTable, _is_noise_row, stitch_pages
from ocrstudio.table import Table


def page(index, height=1500, width=1000, tables=()):
    return SimpleNamespace(index=index, height=height, width=width, tables=list(tables))


def table(rows, y0, y1, x0=80, x1=920, cols=None):
    cols = cols or [(80, 200), (200, 480), (480, 700), (700, 920)]
    return Table(rows=rows, x0=x0, y0=y0, x1=x1, y1=y1, cols=cols)


HEADER = ["序号", "名称", "数量", "金额"]


def test_repeated_header_is_not_duplicated():
    p1 = page(
        0,
        tables=[table([HEADER, ["1", "扫描枪", "12", "15,360"], ["2", "高拍仪", "6", "12,900"]], y0=1150, y1=1480)],
    )
    p2 = page(
        1,
        tables=[table([HEADER, ["3", "标签机", "4", "7,400"], ["4", "平板", "20", "47,980"]], y0=60, y1=400)],
    )

    merged = stitch_pages([p1, p2])
    assert len(merged) == 1
    t = merged[0]
    assert t.pages == [1, 2]
    assert t.parts == 2
    assert t.rows.count(HEADER) == 1
    assert [r[0] for r in t.rows[1:]] == ["1", "2", "3", "4"]


def test_not_merged_when_table_does_not_reach_page_bottom():
    p1 = page(0, tables=[table([HEADER, ["1", "扫描枪", "12", "15,360"]], y0=600, y1=900)])
    p2 = page(1, tables=[table([HEADER, ["9", "别的表", "1", "1"]], y0=60, y1=300)])

    merged = stitch_pages([p1, p2])
    assert len(merged) == 2
    assert merged[0].pages == [1]
    assert merged[1].pages == [2]


def test_not_merged_when_column_count_differs():
    p1 = page(0, tables=[table([HEADER, ["1", "a", "2", "3"]], y0=1150, y1=1480)])
    narrow = table(
        [["序号", "名称"], ["9", "b"]],
        y0=60,
        y1=300,
        cols=[(80, 200), (200, 480)],
    )
    p2 = page(1, tables=[narrow])

    assert len(stitch_pages([p1, p2])) == 2


def test_not_merged_when_columns_misaligned():
    p1 = page(0, tables=[table([HEADER, ["1", "a", "2", "3"]], y0=1150, y1=1480)])
    shifted = table(
        [HEADER, ["9", "b", "2", "3"]],
        y0=60,
        y1=300,
        cols=[(80, 200), (200, 480), (480, 700), (860, 990)],  # 最后一列挪了 160px
    )
    p2 = page(1, tables=[shifted])

    assert len(stitch_pages([p1, p2])) == 2


def test_footer_page_number_row_is_dropped():
    assert _is_noise_row(["第 2 页"])
    assert _is_noise_row(["- 3 -"])
    assert _is_noise_row(["2/5"])
    assert _is_noise_row(["续表"])
    assert not _is_noise_row(["1", "扫描枪", "12", "15,360"])

    p1 = page(0, tables=[table([HEADER, ["1", "a", "2", "3"]], y0=1150, y1=1480)])
    p2 = page(1, tables=[table([HEADER, ["2", "b", "2", "3"], ["第 2 页"]], y0=60, y1=400)])

    merged = stitch_pages([p1, p2])
    assert len(merged) == 1
    assert merged[0].rows[-1][1] == "b"
    assert "第 2 页" not in [c for r in merged[0].rows for c in r]


def test_table_in_middle_of_page_breaks_stitching():
    """同一页里出现第二张表时，后面的表不应被接到前面的表上。"""
    p1 = page(
        0,
        tables=[
            table([HEADER, ["1", "a", "2", "3"]], y0=100, y1=400),
            table([HEADER, ["2", "b", "2", "3"]], y0=1150, y1=1480),
        ],
    )
    p2 = page(1, tables=[table([HEADER, ["3", "c", "2", "3"]], y0=60, y1=300)])

    merged = stitch_pages([p1, p2])
    assert [t.pages for t in merged] == [[1], [1, 2]]


def test_single_page_table_wrapped_as_stitched():
    p1 = page(0, tables=[table([HEADER, ["1", "a", "2", "3"]], y0=200, y1=500)])
    merged = stitch_pages([p1])
    assert len(merged) == 1 and isinstance(merged[0], StitchedTable)
    assert merged[0].page_label == "第1页"


def test_page_label_range():
    t = StitchedTable(rows=[HEADER], pages=[2, 3, 4], parts=3)
    assert t.page_label == "第2-4页"

def test_continuation_without_repeated_header_keeps_all_rows():
    """续表没重复表头（有些报表第二页直接接着写数据），数据不能丢。"""
    p1 = page(0, tables=[table([HEADER, ["1", "a", "2", "3"]], y0=1150, y1=1480)])
    p2 = page(1, tables=[table([["2", "b", "2", "3"], ["3", "c", "2", "3"]], y0=60, y1=330)])

    merged = stitch_pages([p1, p2])
    assert len(merged) == 1
    assert [r[0] for r in merged[0].rows[1:]] == ["1", "2", "3"]


def test_three_page_chain_merges_into_one():
    p1 = page(0, tables=[table([HEADER, ["1", "a", "2", "3"]], y0=1150, y1=1480)])
    p2 = page(1, tables=[table([HEADER, ["2", "b", "2", "3"]], y0=60, y1=1440)])
    p3 = page(2, tables=[table([HEADER, ["3", "c", "2", "3"]], y0=60, y1=300)])

    merged = stitch_pages([p1, p2, p3])
    assert len(merged) == 1
    t = merged[0]
    assert t.parts == 3 and t.pages == [1, 2, 3]
    assert [r[0] for r in t.rows[1:]] == ["1", "2", "3"]
