"""白边自动裁剪的测试（纯逻辑不依赖模型；端到端用例在没装 rapidocr 时跳过）。"""

import importlib.util

import pytest
from PIL import Image, ImageDraw

from ocrstudio.config import Settings
from ocrstudio.trim import content_bbox, otsu_threshold, trim_margins


def make_page(w=1600, h=2200, block=None, fill="white"):
    """白底大页面，可选在 block=(x0,y0,x1,y1) 画一块深色"内容"。"""
    img = Image.new("RGB", (w, h), fill)
    if block:
        d = ImageDraw.Draw(img)
        x0, y0, x1, y1 = block
        d.rectangle([x0, y0, x1, y1], fill=(20, 20, 20))     # 深色块
        for i in range(1, 4):                                 # 中间留 3 条白缝，像文字行
            y = y0 + i * (y1 - y0) // 4
            d.rectangle([x0, y - 4, x1, y + 4], fill="white")
    return img


def test_otsu_threshold_splits_bimodal_image():
    img = make_page(200, 200, block=(40, 40, 160, 160))
    gray = img.convert("L")
    t = otsu_threshold(__import__("numpy").asarray(gray))
    assert 0 < t < 255


def test_small_content_block_in_big_page_is_trimmed_with_padding():
    img = make_page(block=(700, 1000, 1000, 1120))
    box = content_bbox(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 <= 700 and y0 <= 1000 and x1 >= 1000 and y1 >= 1120      # 内容完整保留
    assert x1 - x0 < img.width * 0.5 and y1 - y0 < img.height * 0.5    # 确实裁小了
    assert x0 >= 0 and y0 >= 0 and x1 <= img.width and y1 <= img.height
    out = trim_margins(img)
    assert out.size == (x1 - x0, y1 - y0)


def test_dense_page_is_left_alone():
    img = make_page(800, 1000, block=(60, 60, 740, 940))
    assert content_bbox(img) is None
    assert trim_margins(img) is img


def test_blank_page_is_left_alone():
    img = make_page(800, 1000)
    assert content_bbox(img) is None
    assert trim_margins(img) is img


def test_photo_like_full_ink_is_left_alone():
    # 整页铺满深色（照片/深色扫描底）时墨迹包围盒就是整页，不裁
    img = make_page(600, 800, fill=(40, 40, 40))
    d = ImageDraw.Draw(img)
    d.rectangle([100, 100, 500, 700], fill=(240, 240, 240))
    assert content_bbox(img) is None


def test_small_content_at_corner_is_trimmed():
    img = make_page(1800, 2500, block=(120, 2000, 500, 2100))
    box = content_bbox(img)
    assert box is not None
    assert box[0] >= 0 and box[1] > 1500 and box[3] <= 2500


def test_settings_trim_margins_default_on_and_reported():
    assert Settings().trim_margins is True
    assert Settings().describe()["trim_margins"] is True
    assert Settings(trim_margins=False).describe()["trim_margins"] is False


# ---------------------------------------------------------------------- #
# 端到端：小截图被放进大页 → 不裁一行都认不出，裁了就能认出（需要 rapidocr）
# ---------------------------------------------------------------------- #
@pytest.mark.skipif(
    importlib.util.find_spec("rapidocr") is None, reason="未安装 rapidocr"
)
def test_pipeline_trims_small_content_on_large_page(tmp_path):
    from PIL import ImageFont

    from ocrstudio.pipeline import process_file

    # 1819×2573 的大白页（A4@220DPI），正文只占中间一小块（模拟"微信图片转 PDF"）
    page = Image.new("RGB", (1819, 2573), "white")
    draw = ImageDraw.Draw(page)
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 26
        )
    except Exception:
        font = ImageFont.load_default()
    draw.text((760, 1000), "PHONE 15278012856", fill="black", font=font)
    draw.text((760, 1040), "MAIL zihao71@qq.com", fill="black", font=font)
    src = tmp_path / "tiny_on_a4.png"
    page.save(src)

    def run(trim: bool, keep_original: bool = True):
        s = Settings(mode="auto", trim_margins=trim, keep_original=keep_original, deskew=False,
                     export_pdf=False, export_svg=False, export_html=False, export_md=False,
                     export_json=False, export_xlsx=False)
        doc, _ = process_file(src, s, None)
        return doc.pages[0]

    trimmed = run(True)                    # 识别用裁剪图，导出保留原页面（默认）
    cropped = run(True, keep_original=False)   # 关闭开关：导出裁剪后的图
    raw = run(False)

    text = trimmed.text.replace(" ", "")
    assert "15278012856" in text and "zihao71@qq.com" in text
    # 默认保留原页面：导出的页面尺寸不变，但框坐标被平移回原图位置（文字仍落在原图文字处）
    assert (trimmed.width, trimmed.height) == (1819, 2573)
    assert trimmed.boxes
    xs = [b.x0 for b in trimmed.boxes]
    ys = [b.y0 for b in trimmed.boxes]
    assert 650 <= min(xs) and max(xs) <= 1200
    assert 900 <= min(ys) and max(ys) <= 1200
    assert max(b.x1 for b in trimmed.boxes) <= trimmed.width + 1

    # 关闭「保留原页面」时：导出的就是裁剪后的小图
    assert cropped.width < 1819 * 0.5 and cropped.height < 2573 * 0.5
    assert max(b.x1 for b in cropped.boxes) <= cropped.width + 1

    # 对照：不裁的整页 1819×2573，小字被检测模型缩小后丢字（第二行邮箱整行认不出）
    assert raw.width == 1819
    assert "zihao71@qq.com" not in raw.text.replace(" ", "")