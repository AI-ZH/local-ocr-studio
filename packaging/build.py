"""一键打包脚本：检查依赖 → 调 PyInstaller → 报告产物体积。

用法（在项目根目录）：
    python packaging/build.py
需要先安装打包依赖：
    pip install -e . pyinstaller
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

for _stream in (sys.stdout, sys.stderr):  # Windows 非终端下默认 cp1252，打中文会崩
    try:
        if not _stream.isatty():
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def run(cmd: list[str]) -> None:
    print("$", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("缺少 PyInstaller，请先执行：pip install pyinstaller", file=sys.stderr)
        return 1

    if not (ROOT / "ocrstudio" / "web").is_dir():
        print("找不到 ocrstudio/web，请在项目根目录运行本脚本", file=sys.stderr)
        return 1

    run([sys.executable, "-m", "PyInstaller", "packaging/ocrstudio.spec", "--noconfirm"])

    name = "ocrstudio.exe" if sys.platform.startswith("win") else "ocrstudio"
    artifact = ROOT / "dist" / name
    if not artifact.exists():
        print("打包失败：未见产物", file=sys.stderr)
        return 1
    size = artifact.stat().st_size / 1024 / 1024
    print(f"\n完成：{artifact}（{size:.0f} MB）")
    print("双击或在命令行执行 `ocrstudio serve` 即可打开本地界面。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
