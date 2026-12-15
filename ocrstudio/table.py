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
    # 合并单元格：(起始行, 起始列, 跨行数, 跨列数)，行列均从 1 开始
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)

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
            "merges": [list(m) for m in self.merges],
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
    """用纵向空白投影切出列区间：一条竖带只要没有任何框盖住，就是列间隙。

    统计时把**明显偏宽的框**排除掉——那种框要么是跨列合并的表头（"金额"横跨两列），
    要么是块里混进来的标题。它们的覆盖会填满真实的列间隙，把整张表的列切没。
    排除之后用严格判据（覆盖数为 0 才算间隙），这样"某一列只有几行有字"（比如合并了
    单元格的类别列）不会被误判成间隙，列也就不会丢。
    """
    boxes = [b for row in rows for b in row]
    if not boxes:
        return []
    widths = sorted(b.x1 - b.x0 for b in boxes)
    median_w = widths[len(widths) // 2]
    wide_limit = max(1.6 * median_w, 0.9 * unit)

    width = max(1.0, x_hi - x_lo)
    bin_w = max(1.5, unit / 16.0)
    n_bins = max(1, int(width / bin_w) + 1)
    cover = [0] * n_bins

    def idx(x: float) -> int:
        return max(0, min(n_bins - 1, int((x - x_lo) / bin_w)))

    for box in boxes:
        if (box.x1 - box.x0) > wide_limit:
            continue  # 跨列合并单元格 / 标题，不参与列间隙统计
        for i in range(idx(box.x0), idx(box.x1) + 1):
            cover[i] += 1

    # 量化会把间隙两头各吃掉不到一个 bin，阈值减 1 作为容差
    min_gap_bins = max(2, int(max(5.0, 0.45 * unit) / bin_w) - 1)
    gap_thresh = 0
    bands: list[tuple[float, float]] = []
    run_start = None
    for i, c in enumerate(cover):
        if c <= gap_thresh:
            run_start = i if run_start is None else run_start
            continue
        if run_start is not None:
            if i - run_start >= min_gap_bins:
                bands.append((x_lo + run_start * bin_w, x_lo + i * bin_w))
            run_start = None

    if not bands:
        return []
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
    """把文本框归到某一列。

    跨列的合并单元格归到**最左边**被它盖住的列：合并判据是"这个格子盖住了右邻列、
    且右邻列是空的"，按重叠面积归到偏右的列，方向就反了。
    """
    for i, (c0, c1) in enumerate(cols):
        span = max(1e-6, c1 - c0)
        overlap = max(0.0, min(box.x1, c1) - max(box.x0, c0))
        if overlap / span >= 0.55:
            return i

    best, best_overlap = None, 0.0
    for i, (c0, c1) in enumerate(cols):
        overlap = min(box.x1, c1) - max(box.x0, c0)
        if overlap > best_overlap:
            best, best_overlap = i, overlap
    if best is None:
        centers = [(abs((c0 + c1) / 2 - box.cx), i) for i, (c0, c1) in enumerate(cols)]
        best = min(centers)[1]
    return best


def _table_rows(boxes: list[TextBox], unit: float) -> list[tuple[list[TextBox], float, float]]:
    """表格用的行聚类：普通框按中心点归行，明显偏高的框不参与聚类。

    通用版面重建的 group_lines 是按纵向重叠做传递聚类的——一个竖跨两行的合并单元格
    会把这两行连成一行，行列结构就全错了。表格这里单独处理：高框先挂到与它纵向
    范围相交的第一行，它"跨了几行"由后面的几何判据算出来。
    """
    rows: list[dict] = []
    for box in sorted(boxes, key=lambda b: b.cy):
        tall = (box.y1 - box.y0) > 1.5 * unit
        target = None
        if not tall:
            for row in rows:
                if abs(row["cy"] - box.cy) <= 0.55 * unit:
                    target = row
                    break
        else:
            for row in rows:
                if box.y0 - 2 <= row["cy"] <= box.y1 + 2:
                    target = row
                    break
        if target is None:
            rows.append({"boxes": [box], "cy": box.cy})
        else:
            target["boxes"].append(box)
            if not tall:
                target["cy"] = median([b.cy for b in target["boxes"]])
    rows.sort(key=lambda r: r["cy"])
    return [
        (sorted(r["boxes"], key=lambda b: b.x0), min(b.y0 for b in r["boxes"]), max(b.y1 for b in r["boxes"]))
        for r in rows
    ]


def _covers(lo: float, hi: float, band: tuple[float, float], ratio: float = 0.55) -> bool:
    """这段区间是否占满某个行/列区间（≥55% 即认为跨过了它）。"""
    b0, b1 = band
    span = max(1e-6, b1 - b0)
    inter = max(0.0, min(hi, b1) - max(lo, b0))
    return inter / span >= ratio


def _detect_merges(
    grid: list[list[list[TextBox]]],
    row_bands: list[tuple[float, float]],
    col_bands: list[tuple[float, float]],
) -> list[tuple[int, int, int, int]]:
    """推断合并单元格（1 基的 行,列,跨行,跨列）。

    只用一条硬证据：**文本框本身跨过了相邻格**——横向盖住了右边一列、且那列是空的，
    就说明跨列；纵向同理。这条判据能覆盖"表头里'金额'横跨单价+金额两列"这类真实场景。

    为什么不再加"文字居中于合并区域"的推断：实测在真实 PDF 上假阳性很高
    （某格碰巧居中、或跨行合并的文字落点偏移，就会造出错误合并，把数据挪错行）。
    错误合并比不合并更糟，所以这里宁可漏。**已知限制**：合并单元格的文字只有一行高、
    且垂直居中时（很常见），不会还原成合并区域，值落在它所在的那一行。

    两个方向都要求被盖住的格子确实是空的。
    """
    cells: dict[tuple[int, int], tuple[float, float, float, float]] = {}
    for i, slots in enumerate(grid):
        for j, slot in enumerate(slots):
            if not slot:
                continue
            cells[(i, j)] = (
                min(b.x0 for b in slot),
                min(b.y0 for b in slot),
                max(b.x1 for b in slot),
                max(b.y1 for b in slot),
            )

    merges: list[tuple[int, int, int, int]] = []
    for (i, j), (x0, y0, x1, y1) in sorted(cells.items()):
        colspan = 1
        while (
            j + colspan < len(col_bands)
            and _covers(x0, x1, col_bands[j + colspan])
            and (i, j + colspan) not in cells
        ):
            colspan += 1

        rowspan = 1
        while (
            i + rowspan < len(row_bands)
            and _covers(y0, y1, row_bands[i + rowspan])
            and all((i + rowspan, jj) not in cells for jj in range(j, j + colspan))
        ):
            rowspan += 1

        if colspan > 1 or rowspan > 1:
            merges.append((i + 1, j + 1, rowspan, colspan))
    return merges


# ---------------------------------------------------------------------- #
# 有框线的表：直接读网格线，行列和合并单元格都是"数出来的"，不靠猜
# ---------------------------------------------------------------------- #
def _peaks(profile, thresh: float) -> list[float]:
    """把一维投影里连续超过阈值的区间压成中心坐标。"""
    out: list[float] = []
    start = None
    for i, v in enumerate(profile):
        if v > thresh:
            if start is None:
                start = i
        elif start is not None:
            out.append((start + i - 1) / 2.0)
            start = None
    if start is not None:
        out.append((start + len(profile) - 1) / 2.0)
    # 相邻过近的线合并（粗线会被切出两条）
    merged: list[float] = []
    for v in out:
        if merged and v - merged[-1] < 6:
            merged[-1] = (merged[-1] + v) / 2.0
        else:
            merged.append(v)
    return merged


def _segment_on(mask, axis: str, pos: float, lo: float, hi: float) -> bool:
    """线段 (axis 方向固定) 在 [lo, hi] 区间上是否真的画着线。"""
    import numpy as np

    h, w = mask.shape
    if hi - lo < 4:
        return False
    if axis == "h":
        y0, y1 = max(0, int(pos) - 2), min(h, int(pos) + 3)
        x0, x1 = max(0, int(lo) + 2), min(w, int(hi) - 2)
        if y1 <= y0 or x1 <= x0:
            return False
        band = mask[y0:y1, x0:x1]
        return float((band.max(axis=0) > 0).mean()) > 0.6
    x0, x1 = max(0, int(pos) - 2), min(w, int(pos) + 3)
    y0, y1 = max(0, int(lo) + 2), min(h, int(hi) - 2)
    if y1 <= y0 or x1 <= x0:
        return False
    band = mask[y0:y1, x0:x1]
    return float((band.max(axis=1) > 0).mean()) > 0.6


def _grid_tables(boxes: list[TextBox], image) -> list[Table]:
    """基于框线还原表格：能准确拿到合并单元格（跨行/跨列）。"""
    import cv2
    import numpy as np

    gray = np.asarray(image.convert("L"))
    h, w = gray.shape
    if h < 80 or w < 80:
        return []
    bw = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 12
    )
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(24, w // 28), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(24, h // 28)))
    hlines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk)
    vlines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vk)

    ys = _peaks((hlines > 0).sum(axis=1), max(30, w * 0.12))
    xs = _peaks((vlines > 0).sum(axis=0), max(20, h * 0.05))
    if len(ys) < 3 or len(xs) < 3:
        return []

    n_row, n_col = len(ys) - 1, len(xs) - 1
    if n_row * n_col > 4000:
        return []

    # 并查集：右邻/下邻之间的那条线不存在 => 两个格子其实是同一个合并单元格
    parent = list(range(n_row * n_col))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n_row):
        for j in range(n_col):
            idx = i * n_col + j
            if j + 1 < n_col and not _segment_on(vlines, "v", xs[j + 1], ys[i], ys[i + 1]):
                union(idx, idx + 1)
            if i + 1 < n_row and not _segment_on(hlines, "h", ys[i + 1], xs[j], xs[j + 1]):
                union(idx, idx + n_col)

    groups: dict[int, list[int]] = {}
    for idx in range(n_row * n_col):
        groups.setdefault(find(idx), []).append(idx)

    # 每个合并块的矩形 + 文字
    cells_rect = {}
    for root, members in groups.items():
        rows_i = [m // n_col for m in members]
        cols_j = [m % n_col for m in members]
        i0, i1 = min(rows_i), max(rows_i) + 1
        j0, j1 = min(cols_j), max(cols_j) + 1
        cells_rect[root] = (i0, j0, i1 - i0, j1 - j0)

    grid = [["" for _ in range(n_col)] for _ in range(n_row)]
    merges = []
    for root, (i0, j0, rs, cs) in cells_rect.items():
        y0, y1, x0, x1 = ys[i0], ys[i0 + rs], xs[j0], xs[j0 + cs]
        texts = [
            b
            for b in boxes
            if x0 - 2 <= (b.x0 + b.x1) / 2 <= x1 + 2 and y0 - 2 <= (b.y0 + b.y1) / 2 <= y1 + 2
        ]
        texts.sort(key=lambda b: (round(b.cy / 6), b.x0))
        grid[i0][j0] = "\n".join(t.text for t in texts) if texts else ""
        if rs > 1 or cs > 1:
            merges.append((i0 + 1, j0 + 1, rs, cs))

    # 去掉整行/整列都没字的（表格外的空网格）
    keep_rows = [i for i in range(n_row) if any(grid[i])]
    keep_cols = [j for j in range(n_col) if any(grid[i][j] for i in range(n_row))]
    if len(keep_rows) < MIN_ROWS or len(keep_cols) < MIN_COLS:
        return []

    row_map = {old: new for new, old in enumerate(keep_rows)}
    col_map = {old: new for new, old in enumerate(keep_cols)}

    def remap_span(start: int, length: int, mapping: dict[int, int]) -> tuple[int, int] | None:
        idxs = [k for k in range(start, start + length) if k in mapping]
        if not idxs:
            return None
        new_start = min(mapping[k] for k in idxs)
        new_len = max(mapping[k] for k in idxs) - new_start + 1
        return new_start + 1, new_len

    rows = [[grid[i][j] for j in keep_cols] for i in keep_rows]
    new_merges = []
    for (r0, c0, rs, cs) in merges:
        rspan = remap_span(r0 - 1, rs, row_map)
        cspan = remap_span(c0 - 1, cs, col_map)
        if not rspan or not cspan:
            continue
        if rspan[1] == 1 and cspan[1] == 1:
            continue
        new_merges.append((rspan[0], cspan[0], rspan[1], cspan[1]))

    # 网格真的画在图上，就已经是很强的证据；只要求有一定数量的文字，
    # 不去要求"多数行有两个以上格子"（合并单元格多的表天然不满足）。
    text_cells = sum(1 for r in rows for c in r if c)
    if text_cells < 3:
        return []

    return [
        Table(
            rows=rows,
            x0=xs[keep_cols[0]],
            x1=xs[keep_cols[-1] + 1],
            y0=ys[keep_rows[0]],
            y1=ys[keep_rows[-1] + 1],
            cols=[(xs[j], xs[j + 1]) for j in keep_cols],
            merges=sorted(set(new_merges)),
        )
    ]


def _detect_center_merges(
    rows: list[list[str]],
    cols: list[tuple[float, float]],
    block: list[tuple[list[TextBox], float, float]],
    strays: list[TextBox],
    refilled: dict[tuple[int, int], TextBox],
    unit: float,
) -> list[tuple[int, int, int, int]]:
    """无框线表格里的合并单元格：靠"文字正好落在跨格区间的中线上"判断。

    只有同时满足下面几条才认，宁可漏也不猜错：
    1. 被跨的邻格必须是空的（绝不覆盖已有数据）；
    2. 文字中心与"跨格区间中点"的偏差 < min(0.12×区间宽, 0.6×字高)；
    3. 它离"自己所在一列的中点"明显更远，否则就是普通的列内居中文字；
    4. 文字不能几乎铺满整个跨度（那种本来就是这一段的文字）。
    竖向合并同理：文字落在相邻两行的中点之间，且上下两格为空。
    """
    merges: list[tuple[int, int, int, int]] = []
    if not rows or len(cols) < 2:
        return merges

    # ---- 横向：文字横跨几个空列（可能向左、向右，也可能两边都跨）----
    for r, row in enumerate(rows):
        if r >= len(block):
            break
        row_boxes, _, _ = block[r]
        for c, text in enumerate(row):
            if not text:
                continue
            here = [b for b in row_boxes if _assign(b, cols) == c]
            if len(here) != 1:
                continue
            b = here[0]
            best: tuple[int, int] | None = None
            for i in range(max(0, c - 3), c + 1):
                for j in range(c, min(len(cols) - 1, c + 3) + 1):
                    if j - i < 1:
                        continue
                    if any(row[k] for k in range(i, j + 1) if k != c):
                        continue
                    left, right = cols[i][0], cols[j][1]
                    if right - left <= 0:
                        continue
                    mid = (left + right) / 2.0
                    tol = min(0.12 * (right - left), 0.6 * unit)
                    if abs(b.cx - mid) > tol:
                        continue
                    own_mid = (cols[c][0] + cols[c][1]) / 2.0
                    if abs(b.cx - own_mid) < 0.35 * abs(b.cx - mid) + 0.5 * unit:
                        continue
                    if b.x1 - b.x0 > 0.92 * (right - left):
                        continue
                    if best is None or (j - i) > (best[1] - best[0]):
                        best = (i, j)
            if best is not None:
                merges.append((r + 1, best[0] + 1, 1, best[1] - best[0] + 1))

    # ---- 竖向：整行只有一个格子的文字，落在相邻两行的中间 ----
    centers = [((y0 + y1) / 2.0) for _, y0, y1 in block]
    for b in strays:
        c = _assign(b, cols)
        if c is None:
            continue
        for i in range(len(block) - 1):
            if not (block[i][2] - 0.1 * unit <= b.cy <= block[i + 1][1] + 0.1 * unit):
                continue
            spacing = centers[i + 1] - centers[i]
            if spacing < 1.2 * unit:
                break
            mid = (centers[i] + centers[i + 1]) / 2.0
            if abs(b.cy - mid) > min(0.35 * unit, 0.3 * spacing):
                break
            above = rows[i][c] if c < len(rows[i]) else ""
            below = rows[i + 1][c] if c < len(rows[i + 1]) else ""
            # 上面那格可能已经被"孤儿补回"塞了它自己，这种情况才算空
            if above and refilled.get((i, c)) is not b:
                break
            if below and refilled.get((i + 1, c)) is not b:
                break
            merges.append((i + 1, c + 1, 2, 1))
            break

    return merges


def detect_tables(
    boxes: list[TextBox],
    page_w: float,
    page_h: float,
    min_rows: int = MIN_ROWS,
    min_cols: int = MIN_COLS,
    image=None,
    guess_merges: bool = True,
) -> list[Table]:
    """从一页的文本框里抽出所有表格。

    给了 `image`（渲染出来的页面图）时，先尝试按框线还原——这种方式能准确
    识别合并单元格；图上没有明显框线时再退回纯文本框的启发式切分。
    """
    if not boxes:
        return []
    if image is not None:
        try:
            grid_tables = _grid_tables(boxes, image)
        except Exception:  # 框线识别失败就退回启发式
            grid_tables = []
        if grid_tables:
            return grid_tables
    heights = [b.y1 - b.y0 for b in boxes]
    unit = median(heights) if heights else 12.0

    grid_rows = _table_rows(boxes, unit)
    if len(grid_rows) < min_rows:
        return []

    # 候选表行：一行里有 ≥2 个文本框（表格的一个单元格通常是一个框）
    candidates = [r for r in grid_rows if len(r[0]) >= min_cols]
    if len(candidates) < min_rows:
        return []

    # 连续候选行聚成块，元素是 (boxes, y0, y1)
    blocks: list[list[tuple[list[TextBox], float, float]]] = []
    current: list[tuple[list[TextBox], float, float]] = []
    for row in candidates:
        if not current:
            current = [row]
            continue
        gap = row[1] - current[-1][2]
        if gap > 3.2 * unit or gap < -unit:
            blocks.append(current)
            current = [row]
        else:
            current.append(row)
    if current:
        blocks.append(current)

    tables: list[Table] = []
    for block in blocks:
        if len(block) < min_rows:
            continue
        # 列切分要看"块范围内的所有行"，而不只是候选行：单个格子的行（合并单元格里的文字）
        # 虽然不满足候选条件，但它的位置决定了最左/最右列到底从哪开始。
        top_y, bottom_y = block[0][1], block[-1][2]
        rows_for_cols = [
            r[0] for r in grid_rows if r[1] >= top_y - 2 and r[2] <= bottom_y + 2
        ] or [row[0] for row in block]
        block_boxes = [b for row in rows_for_cols for b in row]
        x_lo = min(b.x0 for b in block_boxes)
        x_hi = max(b.x1 for b in block_boxes)
        cols = _column_bands(rows_for_cols, x_lo, x_hi, unit)
        if len(cols) < min_cols:
            continue

        grid: list[list[list[TextBox]]] = []
        for row in block:
            slots: list[list[TextBox]] = [[] for _ in cols]
            for box in sorted(row[0], key=lambda b: b.x0):
                idx = _assign(box, cols)
                if idx is not None:
                    slots[idx].append(box)
            grid.append(slots)

        rows: list[list[str]] = []
        kept_grid: list[list[list[TextBox]]] = []
        kept_bands: list[tuple[float, float]] = []
        for slots, row_src in zip(grid, block):
            row = [_line_text(slot) for slot in slots]
            if not any(row):
                continue
            rows.append(row)
            kept_grid.append(slots)
            kept_bands.append((row_src[1], row_src[2]))
        if len(rows) < min_rows:
            continue

        # 合并单元格里的文字常常"浮"在几行中间，单独成行、不满足候选行条件，
        # 会被漏掉。把表格范围内没被任何格子用到的框按最近行补回去，避免丢数据。
        used = {id(b) for g in kept_grid for slot in g for b in slot}
        refilled: dict[tuple[int, int], TextBox] = {}
        x_left, x_right = cols[0][0], cols[-1][1]
        y_top, y_bottom = kept_bands[0][0], kept_bands[-1][1]
        for extra in sorted(boxes, key=lambda b: b.cy):
            if id(extra) in used:
                continue
            if not (x_left - 2 <= extra.cx <= x_right + 2 and y_top - 2 <= extra.cy <= y_bottom + 2):
                continue
            gaps = []
            for i, (ry0, ry1) in enumerate(kept_bands):
                gap = 0.0 if ry0 <= extra.cy <= ry1 else min(abs(extra.cy - ry0), abs(extra.cy - ry1))
                gaps.append((gap, i))
            gaps.sort()
            nearest, nearest_i = gaps[0]
            if nearest > unit:
                continue
            col = _assign(extra, cols)
            if col is None:
                continue
            # 就近放，但优先放到空着的格子里：合并单元格的文字居中时，
            # 往往同时在上下两行的"间隙"里，落到已被占用的那行就会丢字。
            cand = [
                i for gap, i in gaps if gap <= nearest + 0.25 * unit and not kept_grid[i][col]
            ]
            if not cand:
                continue
            # 上下都空时取靠上的那一行：合并单元格的文字居中，值应落在合并区间的首行
            best_i = min(cand)
            kept_grid[best_i][col] = [extra]
            rows[best_i][col] = _line_text(kept_grid[best_i][col])
            refilled[(best_i, col)] = extra

        filled = sum(1 for r in rows if sum(1 for c in r if c) >= min_cols)
        if filled < min_rows or filled / len(rows) < 0.6:
            continue

        # 去掉全空列（居中合并的判据基于完整列，先留一份再裁列）
        rows_before_trim = [list(r) for r in rows]
        used_ids = {id(b) for (bs, _, _) in block for b in bs}
        strays = [
            b
            for b in boxes
            if id(b) not in used_ids and block[0][1] - unit <= b.cy <= block[-1][2] + unit
        ]
        keep = [i for i in range(len(cols)) if any(r[i] for r in rows)]
        if len(keep) < min_cols:
            continue
        remap1 = {old + 1: new + 1 for new, old in enumerate(keep)}
        rows = [[r[i] for i in keep] for r in rows]
        raw_merges = _detect_merges(kept_grid, kept_bands, cols)
        if guess_merges:
            raw_merges += _detect_center_merges(rows_before_trim, cols, block, strays, refilled, unit)
        merges = [
            (r, remap1[c], rs, cs)
            for (r, c, rs, cs) in raw_merges
            if c in remap1 and all((c + k) in remap1 for k in range(cs)) and r + rs - 1 <= len(rows)
        ]

        # 合并单元格占着但自己没字的列（比如横跨"单价|金额"的表头），
        # 合并区间本身已经表达了它，单独留一列会让 Excel 多出一条空列。
        anchored = {m[1] for m in merges}
        covered = {c for (_, c0, _, cs) in merges for c in range(c0, c0 + cs)}
        drop = {
            j
            for j in range(1, len(rows[0]) + 1)
            if j in covered and j not in anchored and not any(r[j - 1] for r in rows)
        }
        if drop:
            order = [j for j in range(1, len(rows[0]) + 1) if j not in drop]
            rows = [[r[j - 1] for j in order] for r in rows]
            remap2 = {old: new + 1 for new, old in enumerate(order)}
            fixed = []
            for (r0, c0, rs, cs) in merges:
                cols_in = [c for c in range(c0, c0 + cs) if c in remap2]
                if not cols_in:
                    continue
                fixed.append((r0, remap2[min(cols_in)], rs, len(cols_in)))
            merges = sorted(set(fixed))
            keep = [c for j, c in enumerate(keep, 1) if j not in drop]

        # 合并区间的文字统一放到左上角（Excel 的合并单元格就是这么存的）
        for (r0, c0, rs, cs) in merges:
            r, c = r0 - 1, c0 - 1
            if rows[r][c]:
                continue
            for rr in range(r, min(r + rs, len(rows))):
                hit = [
                    cc
                    for cc in range(c, min(c + cs, len(rows[rr])))
                    if rows[rr][cc]
                ]
                if hit:
                    rows[r][c] = rows[rr][hit[0]]
                    rows[rr][hit[0]] = ""
                    break

        tables.append(
            Table(
                rows=rows,
                x0=cols[keep[0]][0],
                x1=cols[keep[-1]][1],
                y0=block[0][1],
                y1=block[-1][2],
                cols=[tuple(cols[i]) for i in keep],
                merges=sorted(merges),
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
        for (r0, c0, rowspan, colspan) in getattr(table, "merges", []) or []:
            if rowspan == 1 and colspan == 1:
                continue
            anchor = ws.cell(row=r0, column=c0)
            if not anchor.value:
                for rr in range(r0, r0 + rowspan):
                    for cc in range(c0, c0 + colspan):
                        cell = ws.cell(row=rr, column=cc)
                        if cell.value:
                            anchor.value = cell.value
                            cell.value = None
                            break
                    if anchor.value:
                        break
            try:
                ws.merge_cells(
                    start_row=r0,
                    start_column=c0,
                    end_row=r0 + rowspan - 1,
                    end_column=c0 + colspan - 1,
                )
            except Exception:
                continue  # 坐标异常时跳过这一处合并，不影响其它单元格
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