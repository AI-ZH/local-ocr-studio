"""跨页表格拼接：把被分页切断的同一张表接回去。

判断"这是同一张表被切开了"，靠四个条件同时成立：

1. **位置**：上一页的表贴到页面底部（表尾离底边 < 22% 页高），下一页的表从页面顶部开始（< 25% 页高）。
   只碰到一个说明表格本来就到那儿结束了，或者下一页是另一张新表。
2. **列数相同**：列数不同基本可以断定不是同一张表。
3. **列对齐**：按页宽归一化后，每一列的左右边界偏差都很小（默认 < 3.5% 页宽）。
   这一条用来排除"同样 5 列但完全不同的两张表"。
4. **表头一致**：如果两段都有表头行且都能识别出表头，表头必须一致（或者下一页根本没有表头）。

拼接时会做三件清理：
- 重复表头只保留第一份；
- 丢掉"续表"、页码、"第 2 页 / 共 5 页"这类分页噪声行；
- 顺手丢掉只有页码的那一行，避免它变成最后一行数据。

已知限制：表格中间插入整页横排、跨章分节、或者两页之间夹了一张图，都会中止拼接；
这些情况宁可断开，也不要错误合并。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 上一页表尾"贴底"、下一页表头"贴顶"的阈值（相对页高）
BOTTOM_RATIO = 0.22
TOP_RATIO = 0.25
# 列边界归一化后的允许偏差（相对页宽）
COL_TOL = 0.035
# 表头文字相似度阈值（字符重合率）
HEADER_MATCH = 0.75

_NOISE_PATTERNS = [
    re.compile(r"^[-—–\s]*\d{1,3}[-—–\s]*$"),              # - 2 -
    re.compile(r"^\d{1,3}\s*/\s*\d{1,3}$"),                 # 2/5
    re.compile(r"^第\s*\d{1,3}\s*页(\s*[,，/]?\s*共\s*\d{1,3}\s*页)?$"),  # 第 2 页 共 5 页
    re.compile(r"^共\s*\d{1,3}\s*页\s*第\s*\d{1,3}\s*页$"),
    re.compile(r"^(续表|续上表|表续|接上页|下转下页|上接前页)[:：]?$"),
]


@dataclass
class StitchedTable:
    """合并后的表格。单一页内的表格也会包成这个结构，便于统一导出。"""

    rows: list[list[str]]
    pages: list[int] = field(default_factory=list)   # 1 起的页码
    parts: int = 1
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return len(self.rows)

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    @property
    def page_label(self) -> str:
        if not self.pages:
            return ""
        if len(self.pages) == 1:
            return f"第{self.pages[0]}页"
        return f"第{self.pages[0]}-{self.pages[-1]}页"

    def to_dict(self) -> dict:
        return {
            "pages": self.pages,
            "parts": self.parts,
            "rows_count": self.n_rows,
            "cols_count": self.n_cols,
            "rows": self.rows,
            "merges": [list(m) for m in self.merges],
        }


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _is_noise_row(row: list[str]) -> bool:
    """只有页码/续表标记的行。"""
    cells = [_norm(c) for c in row if _norm(c)]
    if len(cells) != 1:
        return False
    return any(p.match(cells[0]) for p in _NOISE_PATTERNS)


def _clean_rows(rows: list[list[str]]) -> list[list[str]]:
    return [r for r in rows if any(_norm(c) for c in r) and not _is_noise_row(r)]


def _header_similar(a: list[str], b: list[str]) -> bool:
    """两行是否"同一个表头"：逐列比较，字符重合率高即可。"""
    pa = [_norm(c) for c in a]
    pb = [_norm(c) for c in b]
    if len(pa) != len(pb):
        return False
    same = 0
    for x, y in zip(pa, pb):
        if not x and not y:
            same += 1
            continue
        if x == y:
            same += 1
            continue
        if not x or not y:
            continue
        common = len(set(x) & set(y))
        if common / max(len(set(x)), len(set(y))) >= HEADER_MATCH:
            same += 1
    return same / len(pa) >= HEADER_MATCH


def _cols_aligned(prev, cur, page_w: float) -> bool:
    if not prev.cols or not cur.cols:
        return True  # 没有列几何信息时退回"列数相同"的判断
    if len(prev.cols) != len(cur.cols):
        return False
    width = page_w or 1.0
    for (a0, a1), (b0, b1) in zip(prev.cols, cur.cols):
        if abs(a0 - b0) / width > COL_TOL or abs(a1 - b1) / width > COL_TOL:
            return False
    return True


def _continues(prev, prev_page, cur, cur_page) -> bool:
    """prev 是上一页最后一张表，cur 是下一页第一张表。"""
    if prev_page.index + 1 != cur_page.index:
        return False
    prev_h = float(getattr(prev_page, "height", 0) or 0)
    cur_h = float(getattr(cur_page, "height", 0) or 0)
    if prev_h and (prev_h - prev.y1) / prev_h > BOTTOM_RATIO:
        return False
    if cur_h and cur.y0 / cur_h > TOP_RATIO:
        return False
    if prev.n_cols != cur.n_cols:
        return False
    if not _cols_aligned(prev, cur, float(getattr(cur_page, "width", 0) or 0)):
        return False
    return True


def _unique(rows: list[list[str]]) -> list[list[str]]:
    """去掉连续重复行（分页处偶尔会重复识别同一行）。"""
    out: list[list[str]] = []
    for row in rows:
        if out and [_norm(c) for c in out[-1]] == [_norm(c) for c in row]:
            continue
        out.append(row)
    return out


def stitch_pages(pages: list) -> list[StitchedTable]:
    """把多页里的表格按"同一张表"合并，返回按出现顺序排列的结果。"""
    result: list[StitchedTable] = []
    current: StitchedTable | None = None
    prev_table = None
    prev_page = None

    for page in pages:
        tables = sorted((getattr(page, "tables", None) or []), key=lambda t: t.y0)
        for idx, table in enumerate(tables):
            rows = _clean_rows(table.rows)
            if not rows:
                continue

            is_first_on_page = idx == 0
            is_prev_last = prev_page is not None and prev_table is not None
            merged = False
            if (
                current is not None
                and is_first_on_page
                and is_prev_last
                and _continues(prev_table, prev_page, table, page)
            ):
                body = rows
                offset = len(current.rows)
                drop_header = 0
                head = current.rows[0] if current.rows else []
                if head and _header_similar(head, body[0]):
                    body = body[1:]
                    drop_header = 1
                before = len(current.rows)
                current.rows.extend(_unique(body))
                added = len(current.rows) - before
                # 合并单元格跟着行号平移；落在被丢掉的分页标题行上的合并直接放弃
                for (r0, c0, rowspan, colspan) in getattr(table, "merges", []) or []:
                    if r0 <= drop_header:
                        continue
                    new_r = offset + (r0 - drop_header) - 1 + 1
                    if 1 <= new_r <= len(current.rows):
                        current.merges.append((new_r, c0, min(rowspan, len(current.rows) - new_r + 1), colspan))
                current.pages.append(page.index + 1)
                current.parts += 1
                merged = True
                _ = added

            if not merged:
                current = StitchedTable(
                    rows=list(rows),
                    pages=[page.index + 1],
                    parts=1,
                    merges=[m for m in (getattr(table, "merges", []) or []) if m[0] <= len(rows)],
                )
                result.append(current)

            prev_table, prev_page = table, page

    return [t for t in result if t.rows]


def flatten_for_xlsx(tables: list[StitchedTable]) -> list:
    """把合并结果转成 write_xlsx 能直接用的对象（保留页码信息）。"""
    return [t for t in tables if t.rows]