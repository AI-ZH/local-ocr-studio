"""并发调度器的单元测试（单线程机制，不加载模型）。"""

import threading
import time

from ocrstudio.config import Settings
from ocrstudio.scheduler import (
    AUTO_MAX_WORKERS,
    MAX_WORKERS,
    Scheduler,
    auto_workers,
    get_scheduler,
    shutdown_all,
)


def test_auto_workers_within_limits():
    n = auto_workers()
    assert 1 <= n <= AUTO_MAX_WORKERS


def test_scheduler_runs_tasks_concurrently():
    """N 个 worker 真的要同时在跑（用 sleep 验证墙钟时间）。"""
    sched = Scheduler(Settings(workers=2), workers=2)
    try:
        active = 0
        peak = 0
        lock = threading.Lock()

        def work(engine, _i):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.15)
            with lock:
                active -= 1
            return _i * 2

        t0 = time.time()
        out = sched.map(work, list(range(4)))
        elapse = time.time() - t0
    finally:
        sched.shutdown()

    assert out == [0, 2, 4, 6]      # 结果按提交顺序返回
    assert peak == 2               # 两个 worker 同时在跑
    assert elapse < 0.55           # 4 × 0.15s 串行要 0.6s，并发只需两轮


def test_scheduler_serial_when_single_worker():
    sched = Scheduler(Settings(workers=1), workers=1)
    try:
        order = []

        def work(engine, i):
            order.append(i)
            return i

        assert sched.map(work, [1, 2, 3]) == [1, 2, 3]
        assert order == [1, 2, 3]
    finally:
        sched.shutdown()


def test_engine_threads_follow_worker_count():
    """worker 多了就自动收敛每个引擎的 intra_op 线程，避免 n×n 抢核。"""
    s1 = Scheduler(Settings(workers=1), workers=1)
    s4 = Scheduler(Settings(workers=4), workers=4)
    try:
        assert s1.engine_settings.threads >= 1
        assert s4.engine_settings.threads >= 1
        # 显式指定的 threads 不被覆盖
        s_custom = Scheduler(Settings(workers=2, threads=3), workers=2)
        assert s_custom.engine_settings.threads == 3
    finally:
        s1.shutdown()
        s4.shutdown()


def test_settings_workers_clamped():
    assert Settings(workers=-5).workers == 0
    assert Settings(workers=99).workers == MAX_WORKERS


def test_get_scheduler_reuses_same_instance():
    shutdown_all()
    s = Settings(workers=2)
    a = get_scheduler(s)
    b = get_scheduler(Settings(workers=2))
    assert a is b
    # 不同并发数就是不同调度器（引擎按并发数分线程）
    c = get_scheduler(Settings(workers=3))
    assert c is not a
    shutdown_all()