"""v0.2.5 修复项的回归测试：离线语言、模型规格校验、多页 SVG 下载、CLI 输出目录、监听稳定性。"""

import importlib.util
import os
import re
import time
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------- #
# 语言 / 模型规格（离线承诺）
# ---------------------------------------------------------------------- #
@pytest.mark.skipif(importlib.util.find_spec("rapidocr") is None, reason="未安装 rapidocr")
def test_offline_languages_map_det_to_supported_values():
    from rapidocr import LangDet, LangRec

    from ocrstudio.config import Settings
    from ocrstudio.engine import _enum_params

    expected = {
        "ch": (LangDet.CH, LangRec.CH),
        "en": (LangDet.EN, LangRec.EN),
        "japan": (LangDet.CH, LangRec.JAPAN),
        "chinese_cht": (LangDet.CH, LangRec.CHINESE_CHT),
    }
    for lang, (det, rec) in expected.items():
        params = _enum_params(Settings(lang=lang).rapidocr_params())
        assert params["Det.lang_type"] is det, lang
        assert params["Rec.lang_type"] is rec, lang
        # 关键：绝不能再出现 PP-OCRv6 检测模型不接受的 MULTI
        assert params["Det.lang_type"] is not LangDet.MULTI


def test_unsupported_lang_and_model_rejected_with_clear_message():
    from ocrstudio.config import Settings

    with pytest.raises(ValueError, match="不支持的语言"):
        Settings(lang="korean")
    with pytest.raises(ValueError, match="未知模型规格"):
        Settings(model_size="tiny")
    with pytest.raises(ValueError, match="未知模型规格"):
        Settings(model_size="medium")


def test_describe_records_table_switches():
    from ocrstudio.config import Settings

    d = Settings(guess_merges=False, stitch_tables=False).describe()
    assert d["guess_merges"] is False
    assert d["stitch_tables"] is False
    d2 = Settings().describe()
    assert d2["guess_merges"] is True and d2["stitch_tables"] is True


def test_openpyxl_declared_as_dependency():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps = re.search(r"dependencies\s*=\s*\[(.*?)\]", text, re.S).group(1)
    assert "openpyxl" in deps


# ---------------------------------------------------------------------- #
# 多页 SVG 下载
# ---------------------------------------------------------------------- #
def test_select_output_picks_svg_page():
    from ocrstudio.server import _select_output

    outputs = {"svg_p1": "a/p1.svg", "svg_p2": "a/p2.svg", "pdf": "a/ocr_searchable.pdf", "xlsx": "a/t.xlsx"}
    assert _select_output(outputs, "svg", None) == "a/p1.svg"
    assert _select_output(outputs, "svg", 2) == "a/p2.svg"
    assert _select_output(outputs, "svg", 9) == "a/p1.svg"      # 越界退回第一页
    assert _select_output(outputs, ".PDF") == "a/ocr_searchable.pdf"
    assert _select_output(outputs, "xlsx") == "a/t.xlsx"
    assert _select_output(outputs, "bogus") is None
    # 单页 SVG 也是 svg_p1 这个 key
    assert _select_output({"svg_p1": "a/ocr.svg"}, "svg", 1) == "a/ocr.svg"


# ---------------------------------------------------------------------- #
# CLI 输出目录
# ---------------------------------------------------------------------- #
def test_collect_skips_output_directory(tmp_path):
    from ocrstudio.cli import _collect

    src = tmp_path / "src"
    src.mkdir()
    (src / "a.png").write_bytes(b"x")
    out = tmp_path / "out"
    (out / "a").mkdir(parents=True)
    (out / "a" / "ocr_searchable.pdf").write_bytes(b"x")   # 上次的导出结果
    (out / "a" / "ocr.json").write_text("{}", encoding="utf-8")

    files = _collect([str(tmp_path)], exclude=out)
    names = [f.name for f in files]
    assert "ocr_searchable.pdf" not in names
    assert "ocr.json" not in names
    assert names == ["a.png"]


def test_same_stem_files_get_distinct_output_dirs():
    from ocrstudio.cli import _output_dirs

    files = [Path("/x/a/scan.pdf"), Path("/x/b/scan.pdf"), Path("/x/c/report.pdf")]
    dirs = _output_dirs(files)
    assert dirs[Path("/x/c/report.pdf")] == "report"
    assert dirs[Path("/x/a/scan.pdf")] != dirs[Path("/x/b/scan.pdf")]
    assert len(set(dirs.values())) == 3


# ---------------------------------------------------------------------- #
# 文件夹监听：等文件写完、覆盖同名文件也能再次触发
# ---------------------------------------------------------------------- #
def test_folder_watcher_waits_for_stable_file_and_handles_overwrite(tmp_path):
    from ocrstudio.watch import FolderWatcher

    w = FolderWatcher(tmp_path, settle=0.0)
    img = tmp_path / "shot.png"
    Image.new("RGB", (10, 10), "white").save(img)

    # 第一次发现：只记签名，不放行（可能还没写完）
    assert w.poll() is None
    # 第二次轮询 size/mtime 不变：放行
    assert w.poll() == img
    # 已经处理过，不再重复
    assert w.poll() is None

    # 同名文件被覆盖（截图工具常用固定文件名）→ 应当再次触发
    time.sleep(0.01)
    Image.new("RGB", (12, 12), "black").save(img)
    assert w.poll() is None   # 先等签名稳定
    assert w.poll() == img

    # 处理中的文件再次变化，也不会丢
    assert w.poll() is None


def test_folder_watcher_ignores_preexisting_files(tmp_path):
    from ocrstudio.watch import FolderWatcher

    Image.new("RGB", (8, 8), "white").save(tmp_path / "old.png")
    w = FolderWatcher(tmp_path, settle=0.0)
    assert w.poll() is None
    assert w.poll() is None


# ---------------------------------------------------------------------- #
# 前端静态资源带版本号
# ---------------------------------------------------------------------- #
def test_index_uses_version_placeholder_not_hardcoded_cache_buster():
    from ocrstudio.config import VERSION

    html = (ROOT / "ocrstudio" / "web" / "index.html").read_text(encoding="utf-8")
    assert "?v=__VERSION__" in html
    assert "?v=0.1.0" not in html
    assert re.search(r"\d+\.\d+\.\d+", VERSION)
    # 前端选项不再出现需要联网下载的模型 / 语言
    for banned in ("value=\"tiny\"", "value=\"medium\"", "value=\"korean\""):
        assert banned not in html

# ---------------------------------------------------------------------- #
# 白边裁剪留白不能太窄：单行短文本裁完仍要整行认出
# ---------------------------------------------------------------------- #
@pytest.mark.skipif(importlib.util.find_spec("rapidocr") is None, reason="未安装 rapidocr")
def test_trim_keeps_single_line_readable(tmp_path):
    from PIL import ImageDraw, ImageFont

    from ocrstudio.config import Settings
    from ocrstudio.pipeline import process_file

    img = Image.new("RGB", (700, 160), "white")
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 40)
    except Exception:
        font = ImageFont.load_default()
    ImageDraw.Draw(img).text((30, 50), "COMMON STEM ONE", fill="black", font=font)
    src = tmp_path / "line.png"
    img.save(src)

    s = Settings(mode="auto", trim_margins=True, deskew=False, export_pdf=False,
                 export_svg=False, export_html=False, export_md=False,
                 export_json=False, export_xlsx=False)
    doc, _ = process_file(src, s, None)
    text = doc.pages[0].text.replace(" ", "")
    assert "COMMONSTEMONE" in text, text
