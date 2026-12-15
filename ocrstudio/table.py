"""表格重建：从行级文本框里还原行列结构，导出 Excel。

思路（不引入第二个模型）：
1. 把一行里被"大间隙"隔开的文本框拆成单元格；
2. 同行里出现 ≥2 个单元格，视为候选表行；
3. 连续候选表行中，把单元格按左边界/中心聚类成列；
4. 列数稳定、且多数行有 ≥2 个非空格的行块，判为表格。

这个做法对**有框线或对齐良好的表**（报价单、清单、报表）效果好；
跨页的同一张表由 `stitch.py` 负责合并；单元格内多行、手工排得歪的表会退化，属于已知限制。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median

from .engine import TextBox
from .layout import Line, group_lines

# 单元格之间的"大间隙"：超过 1.4 倍字高，基本可以确定是两列而不是词间距
GUTTER_RATIO = 1.4
MIN_ROWS = 2
MIN_COLS = 2


@dataclass
class Table:
    rows: list[list[str]]
    x0: float
    y0: float
    x1: float
    y1: float
    # 每列的左右边界，用于判断"下一页的表和这一页的是不是同一张"（跨页拼接）
    cols: list[tuple[float, float]] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    def to_dict(self) -> dict:
        return {
            "rows": self.rows,
            "rows_count": self.n_rows,
            "cols_count": self.n_cols,
            "bbox": [round(self.x0, 1), round(self.y0, 1), round(self.x1, 1), round(self.y1, 1)],
            "cols": [[round(a, 1), round(b, 1)] for a, b in self.cols],
        }


@dataclass
class _Cell:
    text: str
    x0: float
    x1: float
    y0: float
    y1: float

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)


def _line_text(boxes: list[TextBox]) -> str:
    """同一单元格内的多个框拼接成一段文本。"""
    out = ""
    prev: TextBox | None = None
    for box in sorted(boxes, key=lambda b: b.x0):
        piece = box.text.strip()
        if not piece:
            continue
        if prev is not None:
            gap = box.x0 - prev.x1
            tall = min(prev.height, box.height)
            if gap > 0.6 * tall:
                out += " "
            elif out and out[-1].isascii() and out[-1].isalnum() and piece[0].isascii() and piece[0].isalnum():
                out += " "
        out += piece
        prev = box
    return out.strip()


def _column_bands(
    rows: list[list[TextBox]], x_lo: float, x_hi: float, unit: float
) -> list[tuple[float, float]]:
    """用纵向空白投影切出列区间：表格的列之间一定有贯穿整块的空白带。

    按"行覆盖数"统计而不是"框个数"：只要某条竖带在多数行里是空的，就算列间隙。
    这样即使块里混进一行横跨多列的标题（或备注），也不会把整张表的列切没了。
    """
    width = max(1.0, x_hi - x_lo)
    bin_w = max(1.5, unit / 16.0)
    n_bins = max(1, int(width / bin_w) + 1)
    cover = [0] * n_bins
    n_rows = max(1, len(rows))

    def idx(x: float) -> int:
        return max(0, min(n_bins - 1, int((x - x_lo) / bin_w)))

    for row in rows:
        touched: set[int] = set()
        for box in row:
            touched.update(range(idx(box.x0), idx(box.x1) + 1))
        for i in touched:
            cover[i] += 1

    # 覆盖行数少于 60% 的竖带视为间隙（容忍跨列的标题行、单元格内换行）
    limit = max(1, int(round(0.6 * n_rows)))
    # 量化会把间隙两头各吃掉不到一个 bin，阈值减 1 作为容差
    min_gap_bins = max(2, int(max(5.0, 0.45 * unit) / bin_w) - 1)
    bands: list[tuple[float, float]] = []
    run_start = None
    for i, c in enumerate(cover):
        if c < limit:
            run_start = i if run_start is None else run_start
            continue
        if run_start is not None:
            if i - run_start >= min_gap_bins:
                bands.append((x_lo + run_start * bin_w, x_lo + i * bin_w))
            run_start = None

    if not bands:
        return []
    # 由空白带反推列区间
    cols: list[tuple[float, float]] = []
    left = x_lo
    for g0, g1 in bands:
        if g0 - left > 0.5 * unit:
            cols.append((left, g0))
        left = g1
    if x_hi - left > 0.5 * unit:
        cols.append((left, x_hi))
    return cols


def _assign(box: TextBox, cols: list[tuple[float, float]]) -> int | None:
    """按水平重叠面积把文本框归到某一列。"""
    best, best_overlap = None, 0.0
    for i, (c0, c1) in enumerate(cols):
        overlap = min(box.x1, c1) - max(box.x0, c0)
        if overlap > best_overlap:
            best, best_overlap = i, overlap
    if best is None:
        centers = [(abs((c0 + c1) / 2 - box.cx), i) for i, (c0, c1) in enumerate(cols)]
        best = min(centers)[1]
    return best


def detect_tables(
    boxes: list[TextBox],
    page_w: float,
    page_h: float,
    min_rows: int = MIN_ROWS,
    min_cols: int = MIN_COLS,
) -> list[Table]:
    """从一页的文本框里抽出所有表格。"""
    lines = group_lines(boxes)
    if len(lines) < min_rows:
        return []

    heights = [l.height for l in lines]
    unit = median(heights) if heights else 12.0

    # 候选表行：一行里有 ≥2 个文本框（表格的一个单元格通常是一个框）
    candidates = [l for l in lines if len(l.boxes) >= min_cols]
    if len(candidates) < min_rows:
        return []

    # 连续候选行聚成块
    blocks: list[list[Line]] = []
    current: list[Line] = []
    for line in candidates:
        if not current:
            current = [line]
            continue
        gap = line.y0 - current[-1].y1
        if gap > 3.2 * unit or gap < -unit:
            blocks.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        blocks.append(current)

    tables: list[Table] = []
    for block in blocks:
        if len(block) < min_rows:
            continue
        block_boxes = [b for line in block for b in line.boxes]
        x_lo = min(b.x0 for b in block_boxes)
        x_hi = max(b.x1 for b in block_boxes)
        cols = _column_bands([line.boxes for line in block], x_lo, x_hi, unit)
        if len(cols) < min_cols:
            continue

        grid: list[list[list[TextBox]]] = []
        for line in block:
            slots: list[list[TextBox]] = [[] for _ in cols]
            for box in sorted(line.boxes, key=lambda b: b.x0):
                idx = _assign(box, cols)
                if idx is not None:
                    slots[idx].append(box)
            grid.append(slots)

        rows: list[list[str]] = []
        for slots in grid:
            rows.append([_line_text(slot) for slot in slots])
        rows = [r for r in rows if any(r)]
        if len(rows) < min_rows:
            continue
        filled = sum(1 for r in rows if sum(1 for c in r if c) >= min_cols)
        if filled < min_rows or filled / len(rows) < 0.6:
            continue

        # 去掉全空列
        keep = [i for i in range(len(cols)) if any(r[i] for r in rows)]
        if len(keep) < min_cols:
            continue
        rows = [[r[i] for i in keep] for r in rows]

        tables.append(
            Table(
                rows=rows,
                x0=cols[keep[0]][0],
                x1=cols[keep[-1]][1],
                y0=block[0].y0,
                y1=block[-1].y1,
                cols=[tuple(cols[i]) for i in keep],
            )
        )
    return tables


# ---------------------------------------------------------------------- #
# 导出 Excel
# ---------------------------------------------------------------------- #
def _display_width(text: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def write_xlsx(tables: list[Table], out_path, sheet_prefix: str = "表") -> bool:
    """把若干表格写成 xlsx；无表格时返回 False。"""
    if not tables:
        return False
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="D9D9D9")

    for idx, table in enumerate(tables, 1):
        page_label = getattr(table, "page_label", "") or ""
        name = f"{sheet_prefix}{idx}" + (f"（{page_label}）" if page_label else "")
        ws = wb.create_sheet(title=name[:31])
        for r, row in enumerate(table.rows, 1):
            for c, value in enumerate(row, 1):
                cell = ws.cell(row=r, column=c, value=value)
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
                if r == 1:
                    cell.font = Font(bold=True)
        # 列宽按内容长度估算（中文算 2）
        for c in range(1, table.n_cols + 1):
            longest = max((_display_width(str(row[c - 1])) for row in table.rows if c - 1 < len(row)), default=4)
            ws.column_dimensions[get_column_letter(c)].width = min(48, max(8, longest + 2))
        if table.n_rows > 1:
            ws.freeze_panes = "A2"
        parts = int(getattr(table, "parts", 1) or 1)
        if parts > 1:
            ws.sheet_properties.tabColor = "4C7DF0"  # 跨页合并的表标个颜色，便于核对
            ws.print_title_rows = "1:1"

    if not wb.sheetnames:
        return False
    wb.save(out_path)
    return True