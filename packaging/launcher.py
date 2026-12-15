"""PyInstaller 打包入口。

- 双击运行（无参数）→ 直接启动本地 Web 界面，自动打开浏览器；
- 带参数运行时等价于命令行 `ocrstudio`，例如
    ocrstudio serve --port 9000
    ocrstudio 发票.png -o 输出
    ocrstudio watch --clipboard --copy
"""

from __future__ import annotations

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()  # Windows 上避免子进程递归启动
    from ocrstudio.cli import main

    argv = sys.argv[1:]
    if not argv:
        argv = ["serve"]  # 双击即用：直接拉起本地界面
    sys.exit(main(argv))
