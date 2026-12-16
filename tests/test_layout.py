"""版面重建的单元测试（不依赖模型）。"""

from ocrstudio.engine import TextBox
from ocrstudio.layout import build_paragraphs, group_lines, merge_line


def box(x0, y0, x1, y1, text, score=0.99):
    return TextBox(quad=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)], text=text, score=score)


def test_merge_line_keeps_cjk_together_and_spaces_latin():
    line = [box(0, 0, 20, 20, "第"), box(20, 0, 40, 20, "一"), box(45, 0, 80, 20, "条")]
    assert merge_line(line) == "第一条"

    line_en = [box(0, 0, 30, 20, "Total"), box(38, 0, 70, 20, "1,234")]
    assert merge_line(line_en) == "Total 1,234"


def test_group_lines_clusters_same_row():
    boxes = [
        box(0, 0, 100, 20, "标题"),
        box(0, 30, 100, 50, "第二行"),
        box(0, 34, 60, 54, "左侧"),  # 与第二行垂直重叠，应归入同一行
    ]
    lines = group_lines(boxes)
    assert len(lines) == 2
    assert lines[0].text == "标题"


def test_paragraph_split_by_sentence_end():
    boxes = [
        box(0, 0, 400, 30, "第一条 这是一段规范的正文。"),
        box(0, 42, 400, 72, "第二条 这是另一条，与上面不同段。"),
    ]
    paragraphs = build_paragraphs(boxes, page_w=500)
    assert len(paragraphs) == 2
    assert paragraphs[0].startswith("第一条")


def test_wrapped_lines_stay_in_one_paragraph():
    boxes = [
        box(0, 0, 400, 30, "这一段很长，在第一行没有说完，"),
        box(0, 36, 300, 66, "在第二行继续。"),
    ]
    paragraphs = build_paragraphs(boxes, page_w=500)
    assert len(paragraphs) == 1
    assert "继续" in paragraphs[0]


def test_two_column_reading_order():
    boxes = []
    # 左栏三行、右栏三行，中间有巨大空白
    for i in range(3):
        boxes.append(box(0, i * 40, 200, i * 40 + 30, f"左{i}"))
        boxes.append(box(400, i * 40, 600, i * 40 + 30, f"右{i}"))
    # 补足数量，触发分栏检测（>=20 个框）
    for i in range(10):
        boxes.append(box(0, 200 + i * 40, 200, 230 + i * 40, f"左侧额外{i}"))
        boxes.append(box(400, 200 + i * 40, 600, 230 + i * 40, f"右侧额外{i}"))
    paragraphs = build_paragraphs(boxes, page_w=600)
    text = "".join(paragraphs)
    assert text.index("左0") < text.index("右0"), "应先读左栏"
    assert text.index("左0") < text.index("右侧额外9"), "左栏内容应整体早于右栏"

def test_consecutive_label_lines_are_separate_items():
    """两行都是「标签：值」时各自成段（表单/联系方式清单），不能粘成一行。"""
    boxes = [
        box(0, 0, 260, 30, "手机号：15278012856"),
        box(0, 36, 240, 66, "邮箱：zihao71@qq.com"),
    ]
    paragraphs = build_paragraphs(boxes, page_w=400)
    assert paragraphs == ["手机号：15278012856", "邮箱：zihao71@qq.com"]


def test_prose_with_a_colon_still_wraps_normally():
    """正文里偶尔带冒号、换行后不是「标签：值」的，仍按折行合并成一段。"""
    boxes = [
        box(0, 0, 400, 30, "注意事项：请在规定时间内完成全部操作，"),
        box(0, 36, 300, 66, "逾期将不再受理。"),
    ]
    paragraphs = build_paragraphs(boxes, page_w=500)
    assert len(paragraphs) == 1
