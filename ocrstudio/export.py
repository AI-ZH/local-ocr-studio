"""导出层：纯文本、Markdown、JSON、可选中文字的 SVG / HTML（单文件）。"""

from __future__ import annotations

import base64
import html
import io
import json
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image


# ---------------------------------------------------------------------- #
# 数据容器
# ---------------------------------------------------------------------- #
@dataclass
class PageResult:
    index: int
    image: Image.Image
    boxes: list            # list[TextBox]
    dpi: int = 220
    text: str = ""
    elapse: float = 0.0
    tables: list = field(default_factory=list)   # list[table.Table]
    skew: float = 0.0          # 自动纠偏实际旋转的角度（度，逆时针为正；0 = 未纠偏）

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height


@dataclass
class DocResult:
    source: str
    kind: str                 # image / pdf
    pages: list[PageResult]
    settings: dict
    elapse: float = 0.0

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def box_count(self) -> int:
        return sum(len(p.boxes) for p in self.pages)

    @property
    def table_count(self) -> int:
        return sum(len(getattr(p, "tables", []) or []) for p in self.pages)

    @property
    def stitched_tables(self) -> list:
        """跨页合并后的表格；只有一页时就是本页表格。"""
        from .stitch import stitch_pages

        return stitch_pages(self.pages)

    def summary(self) -> dict:
        return {
            "source": self.source,
            "kind": self.kind,
            "pages": self.page_count,
            "boxes": self.box_count,
            "tables": self.table_count,
            "tables_merged": len(self.stitched_tables),
            "chars": len(self.text),
            "elapse": round(self.elapse, 2),
            "settings": self.settings,
        }


# ---------------------------------------------------------------------- #
# 文本类
# ---------------------------------------------------------------------- #
def to_text(doc: DocResult) -> str:
    return "\n\n".join(f"【第 {p.index + 1} 页】\n{p.text}" for p in doc.pages) if doc.page_count > 1 else doc.text


def to_markdown(doc: DocResult) -> str:
    parts = [f"> 由 Local OCR Studio 识别 · {doc.summary()['pages']} 页 · {doc.summary()['chars']} 字\n"]
    for page in doc.pages:
        if doc.page_count > 1:
            parts.append(f"## 第 {page.index + 1} 页\n")
        paragraphs = page.text.split("\n\n") if page.text else []
        parts.extend(f"{p}\n" for p in paragraphs)
    return "\n".join(parts).strip() + "\n"


def to_json(doc: DocResult) -> str:
    payload = {
        "tool": "Local OCR Studio",
        "source": doc.source,
        "kind": doc.kind,
        "elapse_sec": round(doc.elapse, 3),
        "settings": doc.settings,
        "tables_merged": [
            {"pages": t.pages, "parts": t.parts, "rows_count": t.n_rows, "cols_count": t.n_cols}
            for t in doc.stitched_tables
        ],
        "pages": [
            {
                "index": p.index,
                "width": p.width,
                "height": p.height,
                "dpi": p.dpi,
                "skew_deg": round(float(getattr(p, "skew", 0.0)), 2),
                "text": p.text,
                "lines": [b.to_dict() for b in p.boxes],
                "tables": [t.to_dict() for t in (getattr(p, "tables", None) or [])],
            }
            for p in doc.pages
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------- #
# 图片类：文字可选中、可复制
# ---------------------------------------------------------------------- #
def _image_data_uri(image: Image.Image, quality: int = 90) -> str:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def to_svg(page: PageResult, *, transparent_text: bool = True, font_scale: float = 0.86) -> str:
    """生成带隐形文字层的 SVG：图看得到，字选得中、复制得出。"""
    w, h = page.width, page.height
    data_uri = _image_data_uri(page.image)
    fill = "transparent" if transparent_text else "rgba(0,120,255,0.22)"
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        "  <title>OCR 识别结果（文字层可选中复制）</title>",
        f'  <image x="0" y="0" width="{w}" height="{h}" xlink:href="{data_uri}"/>',
        f'  <g fill="{fill}" font-family="Noto Sans CJK SC, Source Han Sans SC, Microsoft YaHei, PingFang SC, sans-serif" '
        'style="white-space:pre" xml:space="preserve">',
    ]
    for box in page.boxes:
        text = html.escape(box.text.strip())
        if not text:
            continue
        size = max(1.0, box.height * font_scale)
        x = round(box.x0, 1)
        y = round(box.y0 + box.height * 0.82, 1)
        lines.append(
            f'    <text x="{x}" y="{y}" font-size="{round(size, 1)}" '
            f'textLength="{round(max(1.0, box.width), 1)}" lengthAdjust="spacingAndGlyphs">{text}</text>'
        )
    lines.append("  </g>")
    lines.append("</svg>")
    return "\n".join(lines)


def to_html(doc: DocResult, *, show_boxes: bool = False) -> str:
    """单文件 HTML：左侧图片 + 覆盖其上的透明文字层，可整段框选复制。"""
    pages_html = []
    for page in doc.pages:
        spans = []
        for box in page.boxes:
            text = html.escape(box.text.strip())
            if not text:
                continue
            size = max(1.0, box.height * 0.84)
            spans.append(
                f'<span class="t" style="left:{box.x0:.1f}px;top:{box.y0:.1f}px;'
                f'width:{max(1.0, box.width):.1f}px;height:{max(1.0, box.height):.1f}px;'
                f'font-size:{size:.1f}px">{text}</span>'
            )
        pages_html.append(
            f'<figure class="page" style="width:{page.width}px;height:{page.height}px">'
            f'<img alt="page {page.index + 1}" src="{_image_data_uri(page.image)}">'
            f'<div class="layer">{"".join(spans)}</div></figure>'
        )

    body_cls = "show-boxes" if show_boxes else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OCR 结果 - {html.escape(doc.source)}</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ margin:0; padding:24px; font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
         background:#f5f6f8; color:#1d2129; }}
  header {{ max-width:900px; margin:0 auto 16px; display:flex; gap:12px; align-items:center; flex-wrap:wrap; }}
  header h1 {{ font-size:16px; margin:0; font-weight:600; }}
  .hint {{ font-size:13px; color:#646a73; }}
  button {{ padding:6px 12px; border-radius:6px; border:1px solid #d0d3d9; background:#fff; cursor:pointer; }}
  button:hover {{ border-color:#3370ff; color:#3370ff; }}
  main {{ max-width:900px; margin:0 auto; display:flex; flex-direction:column; gap:16px; }}
  figure.page {{ position:relative; margin:0; background:#fff; box-shadow:0 1px 3px rgba(0,0,0,.12); }}
  figure.page img {{ width:100%; height:100%; display:block; }}
  .layer {{ position:absolute; inset:0; }}
  .layer .t {{ position:absolute; color:transparent; white-space:pre; overflow:hidden;
              line-height:1; cursor:text; }}
  body.show-boxes .layer .t {{ background:rgba(51,112,255,.16); outline:1px solid rgba(51,112,255,.45); }}
  .layer .t::selection {{ background:rgba(51,112,255,.35); }}
</style>
</head>
<body class="{body_cls}">
<header>
  <h1>{html.escape(doc.source)}</h1>
  <span class="hint">{doc.page_count} 页 · {doc.box_count} 行 · 文字层透明，可直接框选/复制</span>
  <button id="toggle">显示文字框</button>
  <button id="copy">复制全文</button>
</header>
<main>{"".join(pages_html)}</main>
<script>
  const btnToggle = document.getElementById('toggle');
  btnToggle.onclick = () => document.body.classList.toggle('show-boxes');
  document.getElementById('copy').onclick = async () => {{
    const text = [...document.querySelectorAll('.layer .t')].map(el => el.textContent).join('\\n');
    try {{ await navigator.clipboard.writeText(text); btnToggle.blur(); alert('已复制 ' + text.length + ' 个字符'); }}
    catch (err) {{ alert('复制失败，请手动框选'); }}
  }};
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------- #
# 落盘
# ---------------------------------------------------------------------- #
def save_all(doc: DocResult, out_dir: str | Path, settings) -> dict[str, str]:
    """按配置导出全部格式，返回 {格式: 文件路径}。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "ocr"
    files: dict[str, str] = {}

    if getattr(settings, "export_txt", True):
        p = out_dir / f"{stem}.txt"
        p.write_text(to_text(doc), encoding="utf-8")
        files["txt"] = str(p)

    if getattr(settings, "export_md", True):
        p = out_dir / f"{stem}.md"
        p.write_text(to_markdown(doc), encoding="utf-8")
        files["md"] = str(p)

    if getattr(settings, "export_json", True):
        p = out_dir / f"{stem}.json"
        p.write_text(to_json(doc), encoding="utf-8")
        files["json"] = str(p)

    if getattr(settings, "export_pdf", True):
        from .pdf_io import write_searchable_pdf

        p = out_dir / f"{stem}_searchable.pdf"
        write_searchable_pdf(doc.pages, p, metadata={"title": doc.source})
        files["pdf"] = str(p)

    if getattr(settings, "export_svg", True):
        for page in doc.pages:
            suffix = f"_p{page.index + 1}" if doc.page_count > 1 else ""
            p = out_dir / f"{stem}{suffix}.svg"
            p.write_text(to_svg(page), encoding="utf-8")
            files[f"svg{suffix or '_p1'}"] = str(p)

    if getattr(settings, "export_xlsx", True) and doc.table_count:
        from .table import write_xlsx

        p = out_dir / f"{stem}_tables.xlsx"
        if getattr(settings, "stitch_tables", True):
            tables = doc.stitched_tables
        else:
            tables = [t for page in doc.pages for t in (getattr(page, "tables", None) or [])]
        if write_xlsx(tables, p):
            files["xlsx"] = str(p)

    if getattr(settings, "export_html", True):
        p = out_dir / f"{stem}.html"
        p.write_text(to_html(doc), encoding="utf-8")
        files["html"] = str(p)

    return files