"""Local OCR Studio —— 离线图片/PDF 文字识别。

模块划分：
* config   —— 参数预设与环境配置
* engine   —— PP-OCRv6 推理封装（ONNXRuntime）
* layout   —— 版面重建（分栏、行、段落）
* pdf_io   —— PDF 渲染与双层 PDF 生成
* export   —— 文本 / Markdown / JSON / 可选中文字 SVG·HTML
* pipeline —— 单文件处理编排
* server   —— 本地 Web 界面
* cli      —— 命令行
"""

from .config import VERSION

__all__ = ["VERSION"]