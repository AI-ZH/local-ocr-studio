"""剪贴板监听的实机自检：剪切板里先放一张图，再跑本脚本。

用途是把"截图即识别"这条链路在真实系统上跑一遍，而不是靠单元测试模拟：
1. 读剪贴板图片（Windows 用 Pillow 的 ImageGrab，走 CF_DIB）；
2. 同一张图不应该被重复识别（哈希去重）；
3. 把这张图真的过一遍 OCR，确认能出字；
4. 把文字写回剪贴板，确认写成功（回读在 Windows 上由 PowerShell 校验）。

用法：
    python scripts/check_clipboard.py --timeout 20
    python scripts/check_clipboard.py --expect 文字片段
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        if not _stream.isatty():
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from ocrstudio.config import Settings  # noqa: E402
from ocrstudio.pipeline import process_file  # noqa: E402
from ocrstudio.watch import ClipboardWatcher, copy_text  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=float, default=20.0, help="等待剪贴板出现图片的秒数")
    ap.add_argument("--expect", default="", help="期望识别结果里包含的片段")
    args = ap.parse_args()

    print(f"平台：{sys.platform}")
    watcher = ClipboardWatcher()
    image = None
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        image = watcher.poll()
        if image is not None:
            break
        time.sleep(0.5)

    if image is None:
        print(f"✗ {args.timeout:.0f} 秒内没从剪贴板读到图片：{watcher.error or '剪贴板为空或不是位图'}")
        return 1
    print(f"✓ 读到剪贴板图片：{image.width}×{image.height}")

    if watcher.poll() is not None:
        print("✗ 同一张图被重复返回，去重失效")
        return 1
    print("✓ 同一张图不会重复触发")

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "clipboard.png"
        image.save(path)
        settings = Settings(export_pdf=False, export_svg=False, export_html=False, export_xlsx=False)
        doc, _ = process_file(path, settings, None)
    text = doc.text.strip()
    print(f"✓ OCR 得到 {len(text)} 字 / {doc.box_count} 行")
    print("  首行：" + (text.splitlines()[0] if text else "（空）"))

    if not text:
        print("✗ 剪贴板图片没识别出任何文字")
        return 1
    if args.expect and args.expect not in text:
        print(f"✗ 识别结果里没有期望片段：{args.expect}")
        return 1

    if not copy_text(text):
        print("✗ 文字回写剪贴板失败")
        return 1
    print("✓ 文字已写回剪贴板")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
