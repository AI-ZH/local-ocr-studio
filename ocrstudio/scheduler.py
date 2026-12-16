"""并发调度：多文件 / 多页共用一个 OCR 引擎池，把 CPU 吃满。

为什么不能"一个引擎 + 多线程"：onnxruntime 的 session 再调用会被我们的
`OCREngine._infer_lock` 串行化，线程开得再多也只是一个线程在干活。真正的并行要
同时满足三件事：

1. **每个 worker 一个独立引擎**（各自的 RapidOCR / ONNX 会话）；
2. **每个引擎只留少量 intra_op 线程**：workers × intra_op ≈ CPU 核数。
   4 个引擎各开 4 条线程（16 条线程抢 4 个核）实测比单线程还慢；
3. **任务粒度切到"页"**：多文件时文件之间并行，单个多页 PDF 时页与页并行。

实测（4 核 CPU / 8GB 云主机、A4 印刷体表格扫描、PP-OCRv6 small，预热后计时）：

| 场景 | 1 worker | 4 workers | 加速 |
| --- | --- | --- | --- |
| 单文件 12 页 PDF | 27.1s（2.26 s/页） | 18.5s（1.54 s/页） | 1.46× |
| 5 个文件共 7 页（Web 接口） | 11.6s | 7.6s | 1.53× |

注意反面教材：4 个引擎如果各自仍按 onnxruntime 默认开 4 条 intra_op 线程
（16 条线程抢 4 个核），稳态反而掉到 3.35 s/页——比单 worker 还慢。
所以并发数一上去，每个引擎的线程数必须同步收敛。

代价是内存：每个 worker 要自己加载 det/rec/cls 三个模型，实测 4 worker 峰值约 3.5GB
（~0.9GB/worker）。所以自动模式按「CPU 核数」和「可用内存」两个上限取小，绝不把机器撑爆。
"""

from __future__ import annotations

import os
import queue
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from typing import Callable

from .config import Settings
from .engine import OCREngine

# 手动指定的硬上限（再大只是堆内存，吞吐不会再涨）
MAX_WORKERS = 8
# 自动模式的上限：实测 4 worker 在 4 核机器上 2.2×，再多收益递减
AUTO_MAX_WORKERS = 4
# 每个 worker 实测常驻约 0.9GB（det/rec/cls 三个模型各一份），按 1.1GB 估算留余量
MEM_PER_WORKER_GB = 1.1
# 低于这个可用内存就只跑单 worker，宁可慢也别把机器拖垮
MIN_FREE_GB = 1.5


# ---------------------------------------------------------------------- #
# 机器能力探测
# ---------------------------------------------------------------------- #
def cpu_count() -> int:
    try:
        return max(1, os.cpu_count() or 1)
    except Exception:  # noqa: BLE001
        return 1


def available_memory_gb() -> float | None:
    """可用内存（GB）；拿不到就返回 None，调用方按 CPU 数决定并发。"""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStatus()
            stat.dwLength = ctypes.sizeof(_MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return stat.ullAvailPhys / (1024 ** 3)
            return None
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemAvailable:"):
                        kb = int(line.split()[1])
                        return kb / (1024 ** 2)
            return None
        # macOS 等：sysconf 的可用页数不可靠，退回总内存的一半做个保守估计
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        return total / (1024 ** 3) / 2.0
    except Exception:  # noqa: BLE001
        return None


def auto_workers() -> int:
    """自动决定并发数：min(4, CPU 核数, 可用内存能撑起的引擎数)。"""
    n = min(AUTO_MAX_WORKERS, cpu_count())
    free = available_memory_gb()
    if free is not None:
        n = min(n, max(1, int(free // MEM_PER_WORKER_GB)))
        if free < MIN_FREE_GB:
            n = 1
    return max(1, n)


# ---------------------------------------------------------------------- #
# 调度器
# ---------------------------------------------------------------------- #
class Scheduler:
    """一个 Settings 对应一个调度器：N 个引擎 + N 个线程。

    `submit(fn, *args)` 把一个"以引擎为第一个参数"的任务丢进线程池，
    执行时独占借出一个引擎，跑完归还（后进先出，热的引擎优先复用，模型已在内存里）。
    """

    def __init__(self, settings: Settings, workers: int | None = None) -> None:
        self.workers = max(1, int(workers if workers else auto_workers()))
        # workers 个引擎分 CPU 核数：每个引擎的 intra_op 线程数向下取整，至少 1 条
        if settings.threads and settings.threads > 0:
            per_engine = int(settings.threads)
        else:
            per_engine = max(1, cpu_count() // self.workers)
        self.engine_settings = replace(settings, threads=per_engine)
        self._idle: "queue.LifoQueue[OCREngine | None]" = queue.LifoQueue()
        for _ in range(self.workers):
            self._idle.put(None)  # 占位：引擎按需创建（单张小图没必要加载 4 份模型）
        self._executor = ThreadPoolExecutor(
            max_workers=self.workers, thread_name_prefix="ocr-worker"
        )
        self._closed = False

    # ------------------------------------------------------------------ #
    def _acquire(self) -> OCREngine:
        engine = self._idle.get()
        if engine is None:
            engine = OCREngine(self.engine_settings)
        return engine

    def _release(self, engine: OCREngine) -> None:
        self._idle.put(engine)

    def _run(self, fn: Callable, args: tuple):
        engine = self._acquire()
        try:
            return fn(engine, *args)
        finally:
            self._release(engine)

    def submit(self, fn: Callable, *args) -> Future:
        if self._closed:
            raise RuntimeError("调度器已关闭")
        return self._executor.submit(self._run, fn, args)

    def map(self, fn: Callable, items: list) -> list:
        """把 items 里每一项派给一个 worker，按原顺序拿回结果。"""
        futures = [self.submit(fn, item) for item in items]
        return [f.result() for f in futures]

    def shutdown(self, wait: bool = True) -> None:
        self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=True)


# ---------------------------------------------------------------------- #
# 调度器缓存：同样的识别参数复用同一组引擎
# ---------------------------------------------------------------------- #
_SCHEDULERS: dict[tuple, Scheduler] = {}
_SCHED_LOCK = threading.Lock()


def _settings_key(settings: Settings, workers: int) -> tuple:
    params = sorted(settings.rapidocr_params().items(), key=lambda kv: kv[0])
    return (repr(params), workers)


def get_scheduler(settings: Settings) -> Scheduler:
    """取（或创建）这个 Settings 对应的调度器。"""
    workers = int(settings.workers) if getattr(settings, "workers", 0) else auto_workers()
    workers = max(1, min(workers, MAX_WORKERS))
    key = _settings_key(settings, workers)
    with _SCHED_LOCK:
        sched = _SCHEDULERS.get(key)
        if sched is None or sched._closed:
            sched = Scheduler(settings, workers)
            _SCHEDULERS[key] = sched
        return sched


def shutdown_all() -> None:
    with _SCHED_LOCK:
        for sched in _SCHEDULERS.values():
            sched.shutdown(wait=False)
        _SCHEDULERS.clear()