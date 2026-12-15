# 依赖与模型的许可

本项目以 **MIT License** 发布。下列第三方组件保持各自原有许可，全部为宽松协议，
不与 MIT 冲突，也不要求下游开源（无 copyleft 传染）。

## 运行时依赖

| 组件 | 版本区间 | 许可 | 说明 |
| --- | --- | --- | --- |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) | >=3.10.1 | Apache-2.0 | OCR 推理封装，pip 包内自带 PP-OCRv6 det/rec/cls 模型文件 |
| [PaddleOCR PP-OCRv6 模型](https://github.com/PaddlePaddle/PaddleOCR) | v6 | Apache-2.0 | 检测/识别/方向分类权重，随 RapidOCR 分发 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | >=1.18 | MIT | CPU/GPU 推理后端 |
| [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) | >=4.25 | Apache-2.0 / BSD-3-Clause（二选一） | PDF 渲染，**刻意避开 AGPL 的 PyMuPDF** |
| [ReportLab](https://www.reportlab.com/dev/opensource/) | >=4.0 | BSD-3-Clause | 生成双层 PDF 的图像层与文字层 |
| [pypdf](https://github.com/py-pdf/pypdf) | >=4.0 | BSD-3-Clause | PDF 结构处理 |
| [Pillow](https://python-pillow.org/) | >=10.0 | MIT-CMU | 图像读写与预处理 |
| [NumPy](https://numpy.org/) | >=1.24 | BSD-3-Clause | 数值计算 |
| [OpenCV](https://opencv.org/)（经 opencv-python-headless 引入） | 4/5.x | Apache-2.0 | RapidOCR 的图像处理 |
| [FastAPI](https://fastapi.tiangolo.com/) | >=0.110 | MIT | 本地 Web 服务 |
| [Uvicorn](https://www.uvicorn.org/) | >=0.27 | BSD-3-Clause | ASGI 服务器 |
| [python-multipart](https://github.com/Kludex/python-multipart) | >=0.0.9 | Apache-2.0 | 表单上传解析 |
| [openpyxl](https://openpyxl.readthedocs.io/) | >=3.1 | MIT | 生成 .xlsx 表格文件 |

## 需要注意的两个坑

1. **PyMuPDF 是 AGPL-3.0**。很多 PDF OCR 项目直接用它，一旦引入，整个项目事实上必须按 AGPL 开源，
   商业闭源集成也会受限。本项目改用 `pypdfium2` + `pypdf` + `reportlab` 组合，保持协议自由。
2. **换模型要看模型自己的协议**。代码仓库的协议不覆盖权重文件。本项目默认的 PP-OCRv6 权重是 Apache-2.0；
   如果你换成某些学术手写模型（常见 CC-BY-NC 或仅限研究用途），那部分权重不能商用分发，需在
   `NOTICE` 中单独声明或替换。

## 打包

单文件版由 [PyInstaller](https://pyinstaller.org/)（GPL-2.0 **with bootloader exception**）构建。
该例外条款允许以任意协议分发打包后的程序（含闭源、含 MIT），**因此不影响本项目以 MIT 发布**；
但若你修改了 PyInstaller 自身源码再分发，那部分改动需按 GPL-2.0 公开。打包产物内含
ONNX Runtime、OpenCV、NumPy、RapidOCR 与 PP-OCRv6 权重，分发时可执行文件旁附带本文件即可满足署名要求。

## 字体

双层 PDF 的文字层会优先嵌入系统中文字体（Windows 微软雅黑、macOS 苹方/Songti、Linux 文泉驿/Arphic 等），
这些字体**不随本项目分发**，只在用户本机被引用；找不到时退回 PDF 内置 CID 字体 `STSong-Light`。
若你需要分发自带字体，请自行确认字体许可（思源黑体/Noto Sans CJK 为 SIL OFL-1.1，可自由分发）。