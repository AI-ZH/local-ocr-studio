"""全局配置：OCR 参数预设、环境变量、路径解析。"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "Local OCR Studio"
VERSION = "0.2.6"

# 可选的识别模式
MODE_PRINT = "print"        # 印刷体：票据、合同、书籍扫描
MODE_AUTO = "auto"          # 自动：兼顾印刷体与一般手写
MODE_HANDWRITE = "handwrite"  # 手写体：放宽检测阈值，保留连笔小字
MODE_STRONG = "strong"      # 强力：字迹淡、纸张发黄、拍摄质量差时使用
MODES = (MODE_AUTO, MODE_PRINT, MODE_HANDWRITE, MODE_STRONG)

MODE_LABELS = {
    MODE_AUTO: "自动（推荐）",
    MODE_PRINT: "印刷体",
    MODE_HANDWRITE: "手写体",
    MODE_STRONG: "强力（模糊/低对比）",
}

# 各模式对应的检测/识别参数。键名沿用 RapidOCR 的 "分组.字段" 形式。
MODE_PARAMS: dict[str, dict[str, object]] = {
    MODE_PRINT: {
        "Global.text_score": 0.50,
        "Global.max_side_len": 2000,
        "Det.thresh": 0.30,
        "Det.box_thresh": 0.50,
        "Det.unclip_ratio": 1.60,
        "Det.limit_side_len": 736,
    },
    MODE_AUTO: {
        "Global.text_score": 0.45,
        "Global.max_side_len": 2300,
        "Det.thresh": 0.28,
        "Det.box_thresh": 0.45,
        "Det.unclip_ratio": 1.65,
        "Det.limit_side_len": 800,
    },
    MODE_HANDWRITE: {
        "Global.text_score": 0.42,
        "Global.max_side_len": 2600,
        "Det.thresh": 0.24,
        "Det.box_thresh": 0.34,
        "Det.unclip_ratio": 1.75,
        "Det.limit_side_len": 960,
    },
    MODE_STRONG: {
        "Global.text_score": 0.35,
        "Global.max_side_len": 3000,
        "Det.thresh": 0.18,
        "Det.box_thresh": 0.28,
        "Det.unclip_ratio": 1.90,
        "Det.limit_side_len": 1280,
    },
}

# 随 rapidocr pip 包自带的只有 small（det/rec/cls 三个 ONNX）——tiny / medium 需要运行时
# 从 modelscope 下载，和"完全离线"的定位冲突，所以不提供。
MODEL_SIZES = ("small",)

# 离线可用的语言：检测模型是多语种的，识别模型 ch 一份权重覆盖中/英/日/繁体等
LANGS = ("ch", "en", "japan", "chinese_cht")


@dataclass
class Settings:
    """一次识别任务的全部参数。"""

    mode: str = MODE_AUTO
    lang: str = "ch"
    model_size: str = "small"
    dpi: int = 220                 # PDF 渲染分辨率
    upscale: float = 1.0           # 识别前放大倍数（手写小字可设 1.5）
    use_cls: bool = True           # 方向分类（0°/180°）
    device: str = "cpu"            # cpu / cuda
    threads: int = 0               # 每个引擎的 intra_op 线程数；0 = 自动（cpu 核数 // 并发数）
    workers: int = 0               # 并发 worker 数（同时识别几页）；0 = 自动
    model_dir: str | None = None   # 自定义模型目录（离线自备模型时使用）

    # 导出开关
    export_pdf: bool = True        # 双层 PDF
    export_svg: bool = True        # 可选中文字的 SVG 图片
    export_html: bool = True       # 可选中文字的 HTML 图片
    export_txt: bool = True
    export_md: bool = True
    export_json: bool = True
    export_xlsx: bool = True       # 表格 → Excel（识别到表格时才生成）
    stitch_tables: bool = True      # 跨页的同一张表合并成一张（多页 PDF）
    guess_merges: bool = True       # 无框线表格：按"文字落在跨格中线上"猜合并单元格
    deskew: bool = True            # 自动纠偏：检测到页面拍歪（倾角 ≥ 0.8°）时旋转摆正并重识别
    trim_margins: bool = True      # 大面积白边自动裁掉再识别（截图被塞进大页 PDF、扫描件内容只占一小块）
    keep_original: bool = True     # 导出保留原页面（不因裁白边/纠偏缩小输出图；识别仍用裁剪后的图）

    extra_params: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"未知识别模式：{self.mode}")
        if self.model_size not in MODEL_SIZES:
            raise ValueError(f"未知模型规格：{self.model_size}（离线版仅提供：{' / '.join(MODEL_SIZES)}）")
        if self.lang not in LANGS:
            raise ValueError(f"不支持的语言：{self.lang}（离线版仅支持：{' / '.join(LANGS)}）")
        self.dpi = max(72, min(int(self.dpi), 600))
        self.upscale = max(0.5, min(float(self.upscale), 4.0))
        self.workers = max(0, min(int(self.workers or 0), 8))

    # ------------------------------------------------------------------ #
    def rapidocr_params(self) -> dict:
        """转换为 RapidOCR 的参数字典。"""
        params: dict[str, object] = {
            "Global.log_level": "error",
            "Global.use_cls": bool(self.use_cls),
            "Det.model_type": self.model_size,
            "Rec.model_type": self.model_size,
            "Det.lang_type": self.lang,
            "Rec.lang_type": self.lang,
            "Det.ocr_version": "PP-OCRv6",
            "Rec.ocr_version": "PP-OCRv6",
            "EngineConfig.onnxruntime.use_cuda": self.device == "cuda",
        }
        if self.threads:
            params["EngineConfig.onnxruntime.intra_op_num_threads"] = int(self.threads)
        params.update(MODE_PARAMS[self.mode])
        if self.model_dir:
            params["Det.model_dir"] = self.model_dir
            params["Rec.model_dir"] = self.model_dir
            params["Cls.model_dir"] = self.model_dir
        params.update(self.extra_params or {})
        return params

    def describe(self) -> dict:
        return {
            "mode": self.mode,
            "mode_label": MODE_LABELS.get(self.mode, self.mode),
            "lang": self.lang,
            "model_size": self.model_size,
            "dpi": self.dpi,
            "upscale": self.upscale,
            "device": self.device,
            "workers": self.workers,
            "deskew": self.deskew,
            "trim_margins": self.trim_margins,
            "keep_original": self.keep_original,
            "guess_merges": self.guess_merges,
            "stitch_tables": self.stitch_tables,
        }


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def web_dir() -> Path:
    """前端静态资源目录；PyInstaller 单文件包里位于解压出的 _MEIPASS 下。"""
    packed = getattr(sys, "_MEIPASS", None)  # noqa: B009  PyInstaller 运行时注入
    if packed:
        candidate = Path(packed) / "ocrstudio" / "web"
        if candidate.is_dir():
            return candidate
    return Path(__file__).resolve().parent / "web"


def work_root() -> Path:
    """任务输出目录，默认放在用户缓存目录，可用环境变量覆盖。"""
    env = os.environ.get("OCRSTUDIO_WORKDIR")
    if env:
        return Path(env).expanduser().resolve()
    base = os.environ.get("XDG_CACHE_HOME") or os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base).expanduser() / "ocrstudio" / "jobs"
    return Path.home() / ".cache" / "ocrstudio" / "jobs"