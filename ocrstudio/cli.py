"""命令行入口：批量跑目录、单文件识别、启动本地 Web 界面。"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

from .config import LANGS, MODE_LABELS, MODEL_SIZES, Settings, VERSION
from .pipeline import IMAGE_SUFFIXES, PDF_SUFFIXES, process_file
from .scheduler import auto_workers, shutdown_all

SUPPORTED = IMAGE_SUFFIXES | PDF_SUFFIXES


def _ensure_utf8_stdout() -> None:
    """输出被重定向时（CI、日志、管道）强制 UTF-8。

    Windows 上 Python 的标准输出在非终端场景默认走区域编码（如 cp1252），
    打印中文会直接 UnicodeEncodeError 崩掉——这在中文 Windows 的
    计划任务、日志重定向里同样会踩到，所以在入口统一兜住。
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        if getattr(stream, "isatty", lambda: True)():
            continue
        enc = (getattr(stream, "encoding", "") or "").replace("-", "").lower()
        if enc in {"utf8", "utf-8"}:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _collect(targets: list[str], exclude: Path | None = None) -> list[Path]:
    """收集待识别文件。`exclude` 是输出目录：递归目录时跳过它，避免把上次的输出当输入再识别。"""
    files: list[Path] = []
    for target in targets:
        p = Path(target).expanduser()
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if not f.is_file() or f.suffix.lower() not in SUPPORTED:
                    continue
                if exclude is not None and _inside(f, exclude):
                    continue
                files.append(f)
        elif p.is_file():
            files.append(p)
        else:
            print(f"跳过：{target} 不存在", file=sys.stderr)
    return files


def _output_dirs(files: list[Path]) -> dict[Path, str]:
    """批量时每个文件一个输出子目录（按文件名主干）；主干重名的追加序号，避免互相覆盖。"""
    counts: dict[str, int] = {}
    for f in files:
        counts[f.stem] = counts.get(f.stem, 0) + 1
    used: dict[str, int] = {}
    dirs: dict[Path, str] = {}
    for f in files:
        stem = f.stem
        if counts[stem] > 1:
            used[stem] = used.get(stem, 0) + 1
            stem = f"{stem}_{used[stem]}"
        dirs[f] = stem
    return dirs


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
    parser.add_argument(
        "--model", default="small", choices=list(MODEL_SIZES),
        help="模型规格（仅内置 small；tiny/medium 需联网下载，离线版不提供）",
    )
    parser.add_argument("--model-dir", default=None, help="自备 ONNX 模型目录（完全离线使用自己的模型）")
    parser.add_argument("--lang", default="ch", choices=list(LANGS), help="语言：ch / en / japan / chinese_cht")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="推理设备")
    parser.add_argument(
        "--workers",
        type=int,
        default=0,
        help="并发数：同时识别几页（默认 0 = 自动，按 CPU 核数与可用内存决定，最多 4；手动上限 8）",
    )
    parser.add_argument(
        "-f",
        "--format",
        default="pdf,svg,html,txt,md,json,xlsx",
        help="导出格式，逗号分隔：pdf,svg,html,txt,md,json,xlsx",
    )
    parser.add_argument("--zip", action="store_true", help="识别完成后把输出打包成 zip")
    parser.add_argument("--no-stitch", action="store_true", help="不合并跨页表格（默认会把同一张表接回来）")
    parser.add_argument(
        "--no-guess-merges",
        action="store_true",
        help="无框线表格不推断合并单元格（默认会按「文字落在跨格中线上」还原）",
    )
    parser.add_argument(
        "--no-deskew",
        action="store_true",
        help="关闭自动纠偏（默认会检测页面倾斜并旋转摆正后重识别）",
    )
    parser.add_argument(
        "--no-trim",
        action="store_true",
        help="关闭白边自动裁剪（默认内容只占页面一小块时会裁到内容区域再识别）",
    )
    parser.add_argument(
        "--crop-output",
        action="store_true",
        help="导出的图片/双层 PDF 也使用裁剪后的页面（默认保留原页面，白边裁剪只用于识别）",
    )
    parser.add_argument("--version", action="version", version=f"Local OCR Studio {VERSION}")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        from .server import run_server

        return run_server(argv[1:])

    if argv and argv[0] == "watch":
        return run_watch(argv[1:])

    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.targets:
        parser.print_help()
        return 1

    out_root = Path(args.output).expanduser().resolve()
    files = _collect(args.targets, exclude=out_root)
    if not files:
        print("没有找到可识别的文件（支持 PDF 与常见图片格式）", file=sys.stderr)
        return 2

    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    settings = Settings(
        mode=args.mode,
        dpi=args.dpi,
        upscale=args.upscale,
        model_size=args.model,
        model_dir=args.model_dir,
        lang=args.lang,
        device=args.device,
        workers=args.workers,
        export_pdf="pdf" in formats,
        export_svg="svg" in formats,
        export_html="html" in formats,
        export_txt="txt" in formats,
        export_md="md" in formats,
        export_json="json" in formats,
        export_xlsx="xlsx" in formats,
        stitch_tables=not args.no_stitch,
        guess_merges=not args.no_guess_merges,
        deskew=not args.no_deskew,
        trim_margins=not args.no_trim,
        keep_original=not args.crop_output,
    )

    out_root.mkdir(parents=True, exist_ok=True)

    total_boxes = 0
    workers = settings.workers or auto_workers()
    if len(files) > 1 and workers > 1:
        # 多文件并行：每个文件一个线程，页任务再丢给共享引擎池（见 scheduler.py）
        from concurrent.futures import ThreadPoolExecutor, as_completed

        sub_names = _output_dirs(files)

        def _run(path: Path):
            sub = out_root / sub_names[path]
            return process_file(path, settings, sub, progress=None)

        done = 0
        with ThreadPoolExecutor(max_workers=min(workers, len(files))) as pool:
            futures = {pool.submit(_run, path): path for path in files}
            for fut in as_completed(futures):
                path = futures[fut]
                done += 1
                try:
                    doc, outputs = fut.result()
                except Exception as exc:  # noqa: BLE001
                    print(f"[{done}/{len(files)}] {path.name} 失败：{exc}", file=sys.stderr, flush=True)
                    continue
                total_boxes += doc.box_count
                info = doc.summary()
                print(
                    f"[{done}/{len(files)}] {path.name} 完成：{info['pages']} 页 / "
                    f"{info['boxes']} 行 / {info['chars']} 字 / {info['elapse']}s",
                    flush=True,
                )
                for fmt, file_path in outputs.items():
                    print(f"      {fmt:>5}: {file_path}", flush=True)
    else:
        sub_names = _output_dirs(files)
        for i, path in enumerate(files, 1):
            sub = out_root / sub_names[path] if len(files) > 1 else out_root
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
    shutdown_all()
    return 0


# ---------------------------------------------------------------------- #
# 截图监听
# ---------------------------------------------------------------------- #
def run_watch(argv: list[str]) -> int:
    import argparse
    from datetime import datetime

    from PIL import Image

    from .watch import ClipboardWatcher, FolderWatcher, WatchOptions, watch_loop

    parser = argparse.ArgumentParser(
        prog="ocrstudio watch",
        description="截图监听：剪贴板或文件夹里出现新图就自动识别（适合连续截图的场景）。",
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--clipboard", action="store_true", help="监听剪贴板（Win+Shift+S 截图直接识别）")
    source_group.add_argument("--dir", help="监听目录里新增的图片文件")
    parser.add_argument("--recursive", action="store_true", help="递归监听子目录")
    parser.add_argument("-o", "--output", default="ocr-watch", help="结果输出目录（默认 ocr-watch）")
    parser.add_argument("-m", "--mode", default="auto", choices=list(MODE_LABELS))
    parser.add_argument("--dpi", type=int, default=220)
    parser.add_argument("--upscale", type=float, default=1.0)
    parser.add_argument("--model", default="small", choices=list(MODEL_SIZES))
    parser.add_argument("--model-dir", default=None, help="自备 ONNX 模型目录")
    parser.add_argument("--lang", default="ch", choices=list(LANGS))
    parser.add_argument("--copy", action="store_true", help="识别后把文字写回剪贴板，方便直接粘贴")
    parser.add_argument("--interval", type=float, default=1.0, help="轮询间隔秒数（默认 1）")
    parser.add_argument("-f", "--format", default="txt,json,svg,html,xlsx")
    parser.add_argument("--workers", type=int, default=0, help="并发数（默认 0 = 自动）")
    parser.add_argument("--no-stitch", action="store_true", help="不合并跨页表格")
    parser.add_argument(
        "--no-guess-merges", action="store_true", help="无框线表格不推断合并单元格"
    )
    parser.add_argument("--no-deskew", action="store_true", help="关闭自动纠偏")
    parser.add_argument("--no-trim", action="store_true", help="关闭白边自动裁剪")
    parser.add_argument("--crop-output", action="store_true", help="导出的图片/PDF 使用裁剪后的页面（默认保留原页面）")
    args = parser.parse_args(argv)

    if not args.clipboard and not args.dir:
        parser.error("请指定 --clipboard 或 --dir <目录>")

    formats = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    settings = Settings(
        mode=args.mode,
        dpi=args.dpi,
        upscale=args.upscale,
        model_size=args.model,
        model_dir=args.model_dir,
        lang=args.lang,
        workers=args.workers,
        export_pdf="pdf" in formats,
        export_svg="svg" in formats,
        export_html="html" in formats,
        export_txt="txt" in formats,
        export_md="md" in formats,
        export_json="json" in formats,
        export_xlsx="xlsx" in formats,
        stitch_tables=not args.no_stitch,
        guess_merges=not args.no_guess_merges,
        deskew=not args.no_deskew,
        trim_margins=not args.no_trim,
        keep_original=not args.crop_output,
    )

    out_root = Path(args.output).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    if args.clipboard:
        source = ClipboardWatcher(interval=args.interval)
        label = "剪贴板（Win+Shift+S 或 Cmd+Ctrl+Shift+4 截图后会立即识别）"
    else:
        source = FolderWatcher(Path(args.dir), recursive=args.recursive)
        label = f"目录 {Path(args.dir).expanduser()}"

    print(f"Local OCR Studio {VERSION} · 截图监听已启动")
    print(f"  监听对象：{label}")
    print(f"  输出目录：{out_root}")
    print(f"  识别模式：{MODE_LABELS[args.mode]} · 模型 {args.model} · DPI {args.dpi}")
    print("  按 Ctrl+C 退出\n")

    counter = {"n": 0}

    def _process(item):
        counter["n"] += 1
        image = item if isinstance(item, Image.Image) else None
        stem = datetime.now().strftime("%H%M%S")
        sub = out_root / f"{counter['n']:03d}_{stem}"
        sub.mkdir(parents=True, exist_ok=True)
        if image is not None:
            raw_path = sub / "capture.png"
            image.save(raw_path)
            doc, outputs = process_file(raw_path, settings, sub)
        else:
            doc, outputs = process_file(Path(item), settings, sub)
        return doc.text, outputs

    try:
        watch_loop(source, _process, WatchOptions(out_dir=out_root, copy_back=args.copy), interval=args.interval)
    except KeyboardInterrupt:
        print("\n已退出监听")
    finally:
        shutdown_all()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())