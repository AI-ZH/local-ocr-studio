"""「导出保留原页面（不裁剪）」选项的测试。

识别仍可以在裁剪/纠偏后的图上做，但导出（预览/双层 PDF/SVG/HTML/JSON 尺寸）默认
保持原页面尺寸，文本框坐标要准确映射回原图——否则文字层会和图片错位。
"""

import importlib.util

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from ocrstudio.config import Settings
from ocrstudio.deskew import (
    rotate_image,
    rotate_point_forward,
    rotate_point_inverse,
)


# ---------------------------------------------------------------------- #
# 几何：旋转坐标映射必须和 PIL 的 rotate 一致
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize("angle", [10.0, -7.5, 23.0, -41.0])
def test_rotate_point_forward_matches_pil_marker(angle):
    im = Image.new("L", (200, 120), 255)
    ImageDraw.Draw(im).ellipse([50 - 5, 30 - 5, 50 + 5, 30 + 5], fill=0)   # 标记点在 (50,30)
    rot = rotate_image(im.convert("RGB"), angle)
    fx, fy = rotate_point_forward((50, 30), im.size, rot.size, angle)
    arr = np.asarray(rot.convert("L"))
    ys, xs = np.where(arr < 128)                 # 旋转后标记点的实际位置
    assert abs(xs.mean() - fx) < 1.0 and abs(ys.mean() - fy) < 1.0
    # 逆变换能转回原点
    bx, by = rotate_point_inverse((fx, fy), im.size, rot.size, angle)
    assert abs(bx - 50) < 0.01 and abs(by - 30) < 0.01


@pytest.mark.parametrize("angle", [0.5, 90.0, 180.0, 270.0, -13.3])
def test_rotate_point_roundtrip_any_angle(angle):
    rot = rotate_image(Image.new("RGB", (333, 271), "white"), angle)
    p = rotate_point_forward((117.5, 88.25), (333, 271), rot.size, angle)
    back = rotate_point_inverse(p, (333, 271), rot.size, angle)
    assert abs(back[0] - 117.5) < 0.01 and abs(back[1] - 88.25) < 0.01


def test_restore_original_layout_handles_crop_plus_rotation():
    from ocrstudio.engine import TextBox
    from ocrstudio.pipeline import _restore_original_layout

    original = Image.new("RGB", (600, 400), "white")
    offset = (100, 80)
    cropped = original.crop((offset[0], offset[1], offset[0] + 400, offset[1] + 260))
    angle = -4.0
    rotated = rotate_image(cropped, angle)
    rotations = [{"in_size": cropped.size, "out_size": rotated.size, "angle": angle}]

    # 原图上的点 (250, 180) 在识别图里的位置
    p_crop = (250 - offset[0], 180 - offset[1])
    px, py = rotate_point_forward(p_crop, cropped.size, rotated.size, angle)
    box = TextBox(quad=[(px - 20, py - 5), (px + 20, py - 5), (px + 20, py + 5), (px - 20, py + 5)],
                  text="hello", score=0.99)

    export, boxes, tables = _restore_original_layout(original, [box], [], rotations, offset)

    # 导出图 = 原图按同样角度整页旋转，尺寸是整页的，不是裁剪小块
    expected = rotate_image(original, angle)
    assert export.size == expected.size
    assert boxes[0].text == "hello" and not tables
    # 映射后的框中心 = 原图上的点 (250,180) 在导出图里的位置
    ex, ey = rotate_point_forward((250, 180), original.size, expected.size, angle)
    assert abs(boxes[0].cx - ex) < 1.0 and abs(boxes[0].cy - ey) < 1.0


# ---------------------------------------------------------------------- #
# 选项接线：配置、描述、界面、CLI
# ---------------------------------------------------------------------- #
def test_settings_option_and_describe():
    assert Settings().keep_original is True
    assert Settings().describe()["keep_original"] is True
    assert Settings(keep_original=False).describe()["keep_original"] is False


def test_ui_and_cli_expose_option():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    html = (root / "ocrstudio" / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="keep-original"' in html and "checked" in html
    js = (root / "ocrstudio" / "web" / "app.js").read_text(encoding="utf-8")
    assert "keep_original" in js
    from ocrstudio.cli import build_parser

    assert build_parser().parse_args(["--crop-output", "x.png"]).crop_output is True
    assert build_parser().parse_args(["x.png"]).crop_output is False


# ---------------------------------------------------------------------- #
# 端到端：拍摄歪了 + 小内容大页 —— 导出保留整页尺寸，文字框仍落在文字上
# ---------------------------------------------------------------------- #
@pytest.mark.skipif(importlib.util.find_spec("rapidocr") is None, reason="未安装 rapidocr")
def test_rotated_small_content_keeps_full_page_and_aligned_boxes(tmp_path):
    from ocrstudio.pipeline import process_file

    page = Image.new("RGB", (1819, 2573), "white")
    draw = ImageDraw.Draw(page)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30)
    except Exception:
        font = ImageFont.load_default()
    draw.text((700, 1000), "PHONE 15278012856", fill="black", font=font)
    draw.text((700, 1060), "MAIL zihao71@qq.com", fill="black", font=font)
    tilted = rotate_image(page, 4.0)
    src = tmp_path / "tilted_page.png"
    tilted.save(src)

    def run(keep_original: bool):
        s = Settings(mode="auto", trim_margins=True, deskew=True, keep_original=keep_original,
                     export_pdf=False, export_svg=False, export_html=False, export_md=False,
                     export_json=False, export_xlsx=False)
        doc, _ = process_file(src, s, None)
        return doc.pages[0]

    kept = run(True)
    cropped = run(False)

    text = kept.text.replace(" ", "")
    assert "15278012856" in text and "zihao71@qq.com" in text
    # 确实触发了纠偏，且导出图是"整页原图按纠偏角度旋转"后的尺寸（远大于裁剪块）
    assert abs(kept.skew) >= 0.8
    expected_size = rotate_image(tilted, kept.skew).size
    assert kept.image.size == expected_size
    assert kept.width > 1819 and kept.height > 2573
    assert cropped.width < 1819 * 0.5 and cropped.height < 2573 * 0.5

    # 文字框要落在导出图的文字上：框内应有明显墨迹，且至少有一行在页面中心附近
    gray = np.asarray(kept.image.convert("L"))
    assert kept.boxes
    for b in kept.boxes:
        x0, y0, x1, y1 = int(b.x0), int(b.y0), int(b.x1), int(b.y1)
        region = gray[max(0, y0):y1, max(0, x0):x1]
        assert region.size > 0
        assert (region < 128).mean() > 0.02, f"框里没有文字：{b.text} {b.quad}"
    cy = np.mean([b.cy for b in kept.boxes])
    assert 0.3 * kept.height < cy < 0.55 * kept.height