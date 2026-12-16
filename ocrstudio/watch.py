"""截图监听模式：剪贴板 / 文件夹里一出现新图，就自动识别。

典型用法：
* Windows：`Win + Shift + S` 截图 → 剪贴板 → `ocrstudio watch --clipboard`
* macOS：`Cmd + Ctrl + Shift + 4` 截图 → `ocrstudio watch --clipboard`
* 任意系统：截图工具把文件存进某个目录 → `ocrstudio watch --dir ~/Pictures/Screenshots`

识别结果会：写入文件、打印到终端、（可选）回填到剪贴板，方便直接粘贴。
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from PIL import Image

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff"}


# ---------------------------------------------------------------------- #
# 剪贴板
# ---------------------------------------------------------------------- #
def _clipboard_image() -> Image.Image | None:
    """读取剪贴板里的图片；平台不支持时返回 None。"""
    try:
        from PIL import ImageGrab
    except Exception:
        return None
    try:
        data = ImageGrab.grabclipboard()
    except Exception:
        return None
    if isinstance(data, Image.Image):
        return data.convert("RGB")
    return None


def _win_copy_text(text: str) -> bool:
    """Windows 写剪贴板：直接调 Win32 API（CF_UNICODETEXT）。

    不能用 `clip` 管道：它按控制台的区域编码（cp936/cp1252）解码标准输入，
    喂 UTF-16 字节进去会被当成 ANSI，粘出来是乱码——这一点在 CI 里实测复现过。
    走 ctypes 没有依赖，也不受控制台代码页影响。
    """
    import ctypes
    from ctypes import wintypes

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    payload = text.encode("utf-16-le") + b"\x00\x00"
    opened = False
    for _ in range(10):  # 剪贴板可能被别的进程短暂占用
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, payload, len(payload))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            return False
        return True  # 所有权已交给系统，不能自己释放
    finally:
        user32.CloseClipboard()


def copy_text(text: str) -> bool:
    """把文本写回剪贴板（不引入额外依赖）。"""
    if not text:
        return False
    try:
        if sys.platform.startswith("win"):
            if _win_copy_text(text):
                return True
            proc = subprocess.Popen("clip", stdin=subprocess.PIPE, shell=True)
            proc.communicate(text.encode("utf-16le"))
            return proc.returncode == 0
        if sys.platform == "darwin":
            proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
            proc.communicate(text.encode("utf-8"))
            return proc.returncode == 0
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
                proc.communicate(text.encode("utf-8"))
                if proc.returncode == 0:
                    return True
            except FileNotFoundError:
                continue
    except Exception:
        return False
    return False


@dataclass
class ClipboardWatcher:
    interval: float = 1.0
    _last_hash: str | None = None
    error: str | None = None

    def poll(self) -> Image.Image | None:
        image = _clipboard_image()
        if image is None:
            if sys.platform.startswith("linux") and self.error is None:
                self.error = "当前环境读不到剪贴板（需要图形界面 + xclip/wl-copy）"
            return None
        digest = hashlib.md5(image.tobytes()).hexdigest()
        if digest == self._last_hash:
            return None
        self._last_hash = digest
        return image


# ---------------------------------------------------------------------- #
# 文件夹
# ---------------------------------------------------------------------- #
@dataclass
class FolderWatcher:
    path: Path
    recursive: bool = False
    settle: float = 0.35        # 新文件需要 size/mtime 保持不变至少这么久，才算写完
    _seen: dict[str, tuple[int, int]] = field(default_factory=dict)      # 路径 -> (mtime_ns, size)
    _pending: dict[str, tuple[int, int, float]] = field(default_factory=dict)  # 路径 -> 签名 + 首次发现的时刻

    def __post_init__(self) -> None:
        self.path = Path(self.path).expanduser()
        if self.path.exists():
            # 启动时已存在的文件不处理，只看之后新增或内容有变化的文件
            for f in self._iter():
                try:
                    self._seen[str(f)] = self._signature(f)
                except OSError:
                    continue

    def _iter(self) -> Iterator[Path]:
        pattern = "**/*" if self.recursive else "*"
        for f in self.path.glob(pattern):
            if f.is_file() and f.suffix.lower() in IMAGE_SUFFIXES:
                yield f

    @staticmethod
    def _signature(f: Path) -> tuple[int, int]:
        st = f.stat()
        return st.st_mtime_ns, st.st_size

    def poll(self) -> Path | None:
        """返回一个"已经写完的新文件"；没有就返回 None。

        两处防呆：
        * 截图工具可能分几次把字节写进磁盘，文件刚出现时就读会读到半张图——
          要求 size 和 mtime 在两次轮询之间保持不变才放行；
        * 有些工具每次都覆盖同一个文件名（screenshot.png），以前按路径记 _seen 会
          永远认为"见过"——现在按 (mtime, size) 签名比较，内容变了就是新文件。
        """
        now = time.time()
        ready: list[Path] = []
        for f in sorted(self._iter(), key=lambda p: p.stat().st_mtime):
            key = str(f)
            try:
                sig = self._signature(f)
            except OSError:
                continue
            if self._seen.get(key) == sig:
                self._pending.pop(key, None)
                continue
            prev = self._pending.get(key)
            if prev is None or (prev[0], prev[1]) != sig:
                self._pending[key] = (sig[0], sig[1], now)
                continue
            if now - prev[2] < self.settle:
                continue
            self._pending.pop(key, None)
            self._seen[key] = sig
            ready.append(f)

        # 清掉已经不存在的文件记录，长驻进程下 _seen 不会无限增长
        if len(self._seen) > 256:
            alive = {str(f) for f in self._iter()}
            self._seen = {k: v for k, v in self._seen.items() if k in alive}
            self._pending = {k: v for k, v in self._pending.items() if k in alive}
        return ready[0] if ready else None


# ---------------------------------------------------------------------- #
# 主循环
# ---------------------------------------------------------------------- #
@dataclass
class WatchOptions:
    out_dir: Path
    copy_back: bool = False       # 识别完把文字写回剪贴板
    keep_running: bool = True
    log_file: Path | None = None


def watch_loop(
    source,                 # ClipboardWatcher | FolderWatcher
    process,                # callable(PIL.Image | Path) -> (text, files)
    options: WatchOptions,
    stop_flag: Callable[[], bool] = lambda: False,
    on_result: Callable[[str, dict], None] | None = None,
    interval: float = 1.0,
) -> None:
    options.out_dir.mkdir(parents=True, exist_ok=True)
    while not stop_flag():
        try:
            item = source.poll()
        except Exception:
            item = None
        if item is None:
            time.sleep(interval)
            continue

        started = time.time()
        try:
            text, files = process(item)
        except Exception as exc:  # noqa: BLE001
            print(f"[watch] 识别失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            continue

        elapsed = time.time() - started
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        print(f"\n===== {stamp} · {elapsed:.1f}s · {len(text)} 字 =====")
        print(text.strip() or "（未识别到文字）")

        if options.copy_back and text.strip():
            if copy_text(text):
                print("[watch] 文字已复制到剪贴板，可直接 Ctrl+V 粘贴")

        if options.log_file:
            with open(options.log_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(
                    {"time": stamp, "elapsed": round(elapsed, 2), "chars": len(text), "text": text},
                    ensure_ascii=False,
                ) + "\n")

        if on_result:
            on_result(text, files)


def image_from(item) -> Image.Image:
    """统一把监听源产出的东西变成 PIL 图像。"""
    if isinstance(item, Path):
        with Image.open(item) as raw:
            return raw.convert("RGB")
    return item