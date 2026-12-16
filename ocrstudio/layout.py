"""版面重建：把 OCR 文本行按阅读顺序排成行、段落，尽量保留原始版式。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median

from .engine import TextBox

_LATIN = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_NO_LEADING_SPACE = set("，。、）；】》”’！？：；,.;:!?)]}%")


@dataclass
class Line:
    boxes: list[TextBox]

    @property
    def x0(self) -> float:
        return min(b.x0 for b in self.boxes)

    @property
    def y0(self) -> float:
        return min(b.y0 for b in self.boxes)

    @property
    def x1(self) -> float:
        return max(b.x1 for b in self.boxes)

    @property
    def y1(self) -> float:
        return max(b.y1 for b in self.boxes)

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)

    @property
    def text(self) -> str:
        return merge_line(self.boxes)


def _is_latin(ch: str) -> bool:
    return ch in _LATIN


def merge_line(boxes: list[TextBox]) -> str:
    """把同一行的多个文本框拼成一行文本：中文直接相连，西文按间隙补空格。"""
    boxes = sorted(boxes, key=lambda b: b.x0)
    out = ""
    prev: TextBox | None = None
    for box in boxes:
        piece = box.text
        if not piece:
            continue
        if prev is not None:
            gap = box.x0 - prev.x1
            ref = min(prev.height, box.height)
            if gap > 2.2 * ref:
                out += "    "                      # 表格式大间隙
            elif gap > 0.55 * ref and _is_latin(prev.text[-1]) and _is_latin(piece[0]):
                out += " "
            elif gap > 0.9 * ref:
                out += " "                          # 分栏内的词间空隙
            elif _is_latin(prev.text[-1]) and _is_latin(piece[0]):
                out += " "
        out += piece
        prev = box
    return out.strip()


def _v_overlap(a: TextBox, b: TextBox) -> float:
    inter = min(a.y1, b.y1) - max(a.y0, b.y0)
    return inter / min(a.height, b.height)


def group_lines(boxes: list[TextBox]) -> list[Line]:
    """按垂直重叠把文本框聚成行，行内按 x 排序。"""
    if not boxes:
        return []
    remaining = sorted(boxes, key=lambda b: (b.cy, b.x0))
    lines: list[Line] = []
    while remaining:
        seed = remaining.pop(0)
        y0, y1 = seed.y0, seed.y1
        members = [seed]
        changed = True
        while changed:
            changed = False
            for cand in list(remaining):
                overlap = min(y1, cand.y1) - max(y0, cand.y0)
                if overlap > 0.45 * min(y1 - y0, cand.height):
                    members.append(cand)
                    remaining.remove(cand)
                    y0, y1 = min(y0, cand.y0), max(y1, cand.y1)
                    changed = True
        members.sort(key=lambda b: b.x0)
        lines.append(Line(members))
    lines.sort(key=lambda l: (l.cy, l.x0))
    return lines


def _columns(boxes: list[TextBox], x_lo: float, x_hi: float, depth: int = 0) -> list[list[TextBox]]:
    """检测明显的纵向空白分栏（如双栏论文），按列切分以保证阅读顺序。"""
    width = x_hi - x_lo
    if depth >= 2 or len(boxes) < 20 or width <= 1:
        return [boxes]

    bins = 200
    coverage = [0] * bins

    def _bin(x: float) -> int:
        return max(0, min(bins - 1, int((x - x_lo) / width * bins)))

    for box in boxes:
        for i in range(_bin(box.x0), _bin(box.x1) + 1):
            coverage[i] += 1

    lo, hi = int(bins * 0.12), int(bins * 0.88)
    best_len, best_mid, run_start = 0, None, None
    for i in range(lo, hi):
        if coverage[i] == 0:
            run_start = i if run_start is None else run_start
        elif run_start is not None:
            if i - run_start > best_len:
                best_len, best_mid = i - run_start, (run_start + i) // 2
            run_start = None
    if run_start is not None and hi - run_start > best_len:
        best_len, best_mid = hi - run_start, (run_start + hi) // 2

    if best_mid is None or best_len < bins * 0.03:
        return [boxes]

    cut = x_lo + best_mid / bins * width
    left = [b for b in boxes if b.cx < cut]
    right = [b for b in boxes if b.cx >= cut]
    if min(len(left), len(right)) < max(6, len(boxes) * 0.2):
        return [boxes]
    return _columns(left, x_lo, cut, depth + 1) + _columns(right, cut, x_hi, depth + 1)


def _join_lines(prev: str, cur: str) -> str:
    if not prev:
        return cur
    if not cur:
        return prev
    tail, head = prev[-1], cur[0]
    if head in _NO_LEADING_SPACE:
        return prev + cur
    if _is_latin(tail) and _is_latin(head):
        return prev + " " + cur
    if tail == "-" and _is_latin(head):
        return prev + cur
    return prev + cur


# 「标签：值」型的行：冒号前只有很短的标签（姓名：、电话：、邮箱：、第一条：……）
_FIELD_RE = re.compile(r"^[^：:]{1,10}[：:]")


def _is_field_line(line: Line) -> bool:
    return bool(_FIELD_RE.match(line.text.strip()))


def _is_table_row(line: Line, unit: float) -> bool:
    """一行里有 2 个以上明显的大间隙 → 当作表格行，独立成段，避免串行。"""
    boxes = sorted(line.boxes, key=lambda b: b.x0)
    if len(boxes) < 3:
        return False
    gaps = [boxes[i].x0 - boxes[i - 1].x1 for i in range(1, len(boxes))]
    big = [g for g in gaps if g > 1.5 * unit]
    return len(big) >= 2


def build_blocks(boxes: list[TextBox], page_w: float) -> list[tuple[float, str]]:
    """输出 [(y, 段落文本)]，y 用于和表格块一起排序。"""
    paragraphs: list[tuple[float, str]] = []
    for column in _columns(boxes, 0.0, float(page_w)):
        lines = group_lines(column)
        if not lines:
            continue
        heights = [l.height for l in lines]
        unit = median(heights) if heights else 12.0
        gaps = [max(0.0, lines[i].y0 - lines[i - 1].y1) for i in range(1, len(lines))]
        normal_gap = median(gaps) if gaps else 0.4 * unit
        gap_threshold = max(0.55 * unit, 1.75 * normal_gap)
        pitches = [lines[i].cy - lines[i - 1].cy for i in range(1, len(lines))]
        normal_pitch = median(pitches) if pitches else 1.4 * unit

        current: list[Line] = []
        for line in lines:
            table_like = _is_table_row(line, unit)
            if not current:
                if table_like:
                    paragraphs.append((line.y0, _lines_to_paragraph([line])))
                else:
                    current = [line]
                continue
            prev = current[-1]
            gap = line.y0 - prev.y1
            pitch = line.cy - prev.cy
            indent_jump = abs(line.x0 - prev.x0) > 1.6 * unit
            font_jump = abs(line.height - prev.height) > 0.45 * unit
            sentence_end = prev.text.strip()[-1:] in "。！？!?；;"
            new_block = (
                gap > gap_threshold
                or pitch > 1.55 * normal_pitch
                or indent_jump
                or font_jump
                or table_like
                or _is_table_row(prev, unit)
                or (sentence_end and gap > 0.35 * unit)
                # 连续两行都是「标签：值」（手机号：xxx / 邮箱：xxx），是清单项不是一段话被折行
                or (_is_field_line(prev) and _is_field_line(line))
            )
            if new_block:
                paragraphs.append((current[0].y0, _lines_to_paragraph(current)))
                current = [] if table_like else [line]
                if table_like:
                    paragraphs.append((line.y0, _lines_to_paragraph([line])))
            else:
                current.append(line)
        if current:
            paragraphs.append((current[0].y0, _lines_to_paragraph(current)))
    return [(y, t) for y, t in paragraphs if t.strip()]


def build_paragraphs(boxes: list[TextBox], page_w: float) -> list[str]:
    """只要段落文本的便利接口。"""
    return [t for _, t in build_blocks(boxes, page_w)]


def _lines_to_paragraph(lines: list[Line]) -> str:
    text = ""
    for line in lines:
        text = _join_lines(text, line.text.strip())
    return text.strip()


def table_text(table) -> str:
    """表格转成制表符分隔的文本块，便于粘贴进 Excel。"""
    return "\n".join("\t".join(cell for cell in row) for row in table.rows)


def _in_table(box: TextBox, table) -> bool:
    return table.x0 - 2 <= box.cx <= table.x1 + 2 and table.y0 - 2 <= box.cy <= table.y1 + 2


def page_text(boxes: list[TextBox], page_w: float, tables=None) -> str:
    """整页文本：正文按段落、表格按行列（制表符分隔），按纵向顺序合并。

    表格区域会从正文里剔除，否则表格的列间隙会被误当成"分栏"，把一行拆成两段。
    """
    tables = list(tables or [])
    if not tables:
        return "\n\n".join(build_paragraphs(boxes, page_w))

    table_boxes = [b for b in boxes if any(_in_table(b, t) for t in tables)]
    keep = [b for b in boxes if not any(_in_table(b, t) for t in tables)]

    blocks = build_blocks(keep, page_w) + [(t.y0, table_text(t)) for t in tables]
    blocks.sort(key=lambda item: item[0])
    text = "\n\n".join(t for _, t in blocks if t.strip())
    if not keep and not table_boxes:
        return text
    return text