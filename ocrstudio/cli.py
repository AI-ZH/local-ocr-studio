"""命令行入口：批量跑目录、单文件识别、启动本地 Web 界面。"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

from .config import MODE_LABELS, MODEL_SIZES, Settings, VERSION
from .pipeline import IMAGE_SUFFIXES, PDF_SUFFIXES, process_file

SUPPORTED = IMAGE_SUFFIXES | PDF_SUFFIXES


def _collect(targets: list[str]) -> list[Path]:
    files: list[Path] = []
    for target in targets:
        p = Path(target).expanduser()
        if p.is_dir():
            files.extend(sorted(f for f in p.rglob("*") if f.suffix.lower() in SUPPORTED))
        elif p.is_file():
            files.append(p)
        else:
            print(f"跳过：{target} 不存在", file=sys.stderr)
    return files


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ocrstudio",
        description="Local OCR Studio —— 完全离线的图片/PDF 文字识别（支持手写体），输出双层 PDF 与可复制文字的图片。",
    )
    parser.add_argument("targets", nargs="*", help="待识别文件或目录")
    parser.add_argument("-o", "--output", default="ocr-out", help="输出目录（默认 ocr-out）")
    parser.add_argument("-m", "--mode", default="auto", choices=list(MODE_LABELS), help="识别模式")
    parser.add_argument("-d", "--dpi", type=int, default=220, help="PDF 渲染 DPI（默认 220）")
    parser.add_argument("--upscale", type=float, default=1.0, help="识别前放大倍数（手写小字可设 1.5）")
    parser.add_argument("--model", default="small", choices=list(MODEL_SIZES), help="模型规格：tiny/small/medium")
    parser.add_argument("--lang", default="ch", help="语言：ch / en / japan 等")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="推理设备")
    parser.add_argument(
        "-f",
        "--format",
        default="pdf,svg,html,txt,md,json",
        help="导出格式，逗号分隔：pdf,svg,html,txt,md,json",
    )
    parser.add_argument("--zip", action="store_true", help="识别完成后把输出打包成 zip")
    parser.add_argument("--version", action="version", version=f"Local OCR Studio {VERSION}")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        from .server import run_server

        return run_server(argv[1:])

    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.targets:
        parser.print_help()
        return 1

    files = _collect(args.targets)
    if not files:
        print("没有找到可识别的文件（支持 PDF 与常见图片格式）", file=sys.stderr)
        return 2

    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    settings = Settings(
        mode=args.mode,
        dpi=args.dpi,
        upscale=args.upscale,
        model_size=args.model,
        lang=args.lang,
        device=args.device,
        export_pdf="pdf" in formats,
        export_svg="svg" in formats,
        export_html="html" in formats,
        export_txt="txt" in formats,
        export_md="md" in formats,
        export_json="json" in formats,
    )

    out_root = Path(args.output).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    total_boxes = 0
    for i, path in enumerate(files, 1):
        sub = out_root / path.stem if len(files) > 1 else out_root
        print(f"[{i}/{len(files)}] {path.name} …", flush=True)

        def _progress(done: int, total: int, msg: str) -> None:
            if total > 1:
                print(f"    {msg}", flush=True)

        try:
            doc, outputs = process_file(path, settings, sub, progress=_progress)
        except Exception as exc:  # noqa: BLE001
            print(f"    失败：{exc}", file=sys.stderr)
            continue

        total_boxes += doc.box_count
        info = doc.summary()
        print(
            f"    完成：{info['pages']} 页 / {info['boxes']} 行 / {info['chars']} 字 / {info['elapse']}s",
            flush=True,
        )
        for fmt, file_path in outputs.items():
            print(f"      {fmt:>5}: {file_path}", flush=True)

    if args.zip:
        zip_path = out_root.with_suffix(".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in out_root.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(out_root))
        print(f"已打包：{zip_path}")

    print(f"\n共 {len(files)} 个文件，{total_boxes} 行文本，输出目录：{out_root}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())