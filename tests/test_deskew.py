"""自动纠偏的单元测试（机制部分不依赖模型，端到端用例在没装 rapidocr 时跳过）。"""

import importlib.util
import math

import pytest
from PIL import Image

from ocrstudio.config import Settings
from ocrstudio.deskew import box_tilt, deskew, quad_long_edge, rotate_image
from ocrstudio.engine import TextBox


def make_box(cx, cy, width, height, angle_deg=0.0, text="一行字"):
    """以 (cx, cy) 为中心、长边为 width、倾角为 angle_deg 的文本框四边形。"""
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), -math.sin(rad)   # 屏幕坐标 y 向下
    vx, vy = -uy, ux                        # 垂直方向
    hw, hh = width / 2, height / 2
    quad = [
        (cx - hw * ux + hh * vx, cy - hw * uy + hh * vy),
        (cx + hw * ux + hh * vx, cy + hw * uy + hh * vy),
        (cx + hw * ux - hh * vx, cy + hw * uy - hh * vy),
        (cx - hw * ux - hh * vx, cy - hw * uy - hh * vy),
    ]
    return TextBox(quad=quad, text=text, score=0.9)


# ---------------------------------------------------------------------- #
# 倾角估计
# ---------------------------------------------------------------------- #
def test_quad_long_edge_picks_the_long_side_left_to_right():
    quad = [(10, 20), (110, 20), (110, 40), (10, 40)]
    length, x0, y0, x1, y1 = quad_long_edge(quad)
    assert length == pytest.approx(100)
    assert (x0, y0, x1, y1) == (pytest.approx(10), 20, pytest.approx(110), 20)


def test_box_tilt_positive_when_text_tilted_counter_clockwise():
    # 逆时针倾斜 3°：右端比左端高（屏幕坐标 y 更小）
    boxes = [make_box(300, 100 + i * 60, 500, 40, angle_deg=3.0) for i in range(6)]
    assert box_tilt(boxes) == pytest.approx(3.0, abs=0.05)


def test_box_tilt_weighted_by_width_ignores_outliers():
    wide = [make_box(300, 100 + i * 60, 600, 36, angle_deg=-4.0) for i in range(4)]
    narrow = [make_box(40, 50 + i * 40, 20, 16, angle_deg=25.0) for i in range(6)]
    assert box_tilt(wide + narrow) == pytest.approx(-4.0, abs=0.1)


def test_box_tilt_zero_for_straight_and_degenerate_inputs():
    assert box_tilt([]) == 0.0
    straight = [make_box(200, 100 + i * 50, 300, 30) for i in range(3)]
    assert abs(box_tilt(straight)) < 1e-6
    # 竖排（长边竖直）和过短的框不参与
    assert box_tilt([make_box(100, 100, 300, 30, angle_deg=90.0)]) == 0.0
    assert box_tilt([make_box(100, 100, 5, 3)]) == 0.0


# ---------------------------------------------------------------------- #
# 纠偏流程
# ---------------------------------------------------------------------- #
def test_rotate_image_expands_canvas_and_fills_white():
    img = Image.new("RGB", (200, 100), (0, 0, 0))
    out = rotate_image(img, -3.0)
    assert out.width > 200 or out.height > 100
    assert out.getpixel((0, 0)) == (255, 255, 255)


def test_deskew_does_nothing_when_page_is_straight():
    img = Image.new("RGB", (400, 300), "white")
    boxes = [make_box(200, 100 + i * 60, 300, 30) for i in range(4)]
    calls = []

    def recognize(image):
        calls.append(image)
        return boxes

    out_img, out_boxes, skew = deskew(img, boxes, recognize)
    assert skew == 0.0
    assert out_img is img and out_boxes is boxes
    assert calls == []          # 没有触发第二遍识别


def test_deskew_rotates_by_minus_tilt_and_uses_second_pass_result(tmp_path):
    img = Image.new("RGB", (500, 400), "white")
    tilted = [make_box(250, 100 + i * 70, 360, 36, angle_deg=4.0) for i in range(4)]
    calls = []

    def recognize(image):
        calls.append(image.size)
        # 第二遍：旋转后文字应当已经摆正
        return [make_box(250, 100 + i * 70, 360, 36, angle_deg=0.0) for i in range(4)]

    out_img, out_boxes, skew = deskew(img, tilted, recognize)
    assert skew == pytest.approx(-4.0, abs=0.05)     # 逆时针歪 4° → 顺时针转 4°
    assert len(calls) == 1                           # 只补了一遍识别
    assert out_img.size == calls[0] and out_img.size != img.size
    assert abs(box_tilt(out_boxes)) < 0.05


def test_deskew_rolls_back_when_rotation_loses_boxes():
    img = Image.new("RGB", (500, 400), "white")
    tilted = [make_box(250, 100 + i * 70, 360, 36, angle_deg=5.0) for i in range(6)]

    def recognize(image):
        return tilted[:1]       # 只剩 1 个框 → 视为估错方向，回退

    out_img, out_boxes, skew = deskew(img, tilted, recognize)
    assert out_img is img and out_boxes is tilted and skew == 0.0


def test_deskew_skips_when_too_few_boxes():
    img = Image.new("RGB", (500, 400), "white")
    boxes = [make_box(250, 100, 360, 36, angle_deg=5.0)]
    out_img, out_boxes, skew = deskew(img, boxes, lambda im: boxes)
    assert skew == 0.0 and out_img is img


def test_settings_deskew_default_on_and_reported():
    assert Settings().deskew is True
    assert Settings().describe()["deskew"] is True
    assert Settings(deskew=False).describe()["deskew"] is False


# ---------------------------------------------------------------------- #
# 端到端：拍歪的印刷页 → 纠偏后识别仍然正确（需要 rapidocr）
# ---------------------------------------------------------------------- #
@pytest.mark.skipif(
    importlib.util.find_spec("rapidocr") is None, reason="未安装 rapidocr"
)
def test_pipeline_deskews_tilted_page(tmp_path):
    from PIL import ImageDraw, ImageFont

    from ocrstudio.pipeline import process_file

    img = Image.new("RGB", (1000, 420), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 46)
    except Exception:
        font = ImageFont.load_default()
    draw.text((60, 90), "INVOICE 2026 TOTAL 1234", fill="black", font=font)
    draw.text((60, 230), "PAYMENT RECEIVED 5678", fill="black", font=font)
    tilted = img.rotate(4.0, resample=Image.BICUBIC, expand=False, fillcolor=(255, 255, 255))
    src = tmp_path / "tilted.png"
    tilted.save(src)

    off = Settings(mode="print", deskew=False, export_pdf=False, export_svg=False,
                   export_html=False, export_md=False, export_json=False, export_xlsx=False)
    doc_off, _ = process_file(src, off, None)
    assert doc_off.pages[0].skew == 0.0

    on = Settings(mode="print", deskew=True, export_pdf=False, export_svg=False,
                  export_html=False, export_md=False, export_json=False, export_xlsx=False)
    doc_on, _ = process_file(src, on, None)
    page = doc_on.pages[0]
    assert page.skew == pytest.approx(-4.0, abs=0.6)      # 逆时针歪 4° → 转回 -4°
    assert abs(box_tilt(page.boxes)) < 0.5                # 纠偏后框已经水平
    assert "INVOICE" in doc_on.text.upper() and "1234" in doc_on.text
    # 纠偏后的页面图尺寸因 expand 略有变大，但框坐标仍与图一致（不越界）
    assert max(b.x1 for b in page.boxes) <= page.width + 1
    assert max(b.y1 for b in page.boxes) <= page.height + 1