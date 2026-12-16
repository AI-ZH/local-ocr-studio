# Local OCR Studio

**完全离线的图片 / PDF 文字识别工具。** 上传图片或 PDF，得到「双层 PDF」和「文字可以选中复制的图片」，
支持手写体，CPU 即可跑，文件不出本机。

[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab.svg)](https://www.python.org/)
[![Engine](https://img.shields.io/badge/engine-PP--OCRv6%20%C2%B7%20ONNX-16a34a.svg)](#技术选型)
[![Offline](https://img.shields.io/badge/network-not%20required-success.svg)](#真的离线吗)

![主界面](docs/screenshots/ui-home.png)

识别结果：图片上覆盖一层透明文字，直接框选就能复制；右侧同时给出结构化文本。

![识别结果](docs/screenshots/ui-result.png)

---

## 它解决什么问题

扫描件、手机拍的合同、手写笔记、PDF 资料……这些"图片里的文字"没法搜索、没法复制、没法归档建库。
市面上的在线 OCR 要把文件传到别人的服务器，涉密材料、个人隐私、内部资料不能这么处理。

这个工具把整条链路放在本机：

```
图片 / PDF  →  渲染与预处理  →  PP-OCRv6 识别  →  版面重建  →  双层 PDF / 可选中图片 / 文本
```

## 功能

- **格式**：JPG / PNG / BMP / TIFF / WebP / GIF / PDF（多页），支持多文件批量。
- **手写体**：内置四档识别模式（自动 / 印刷体 / 手写体 / 强力），手写模式放宽检测阈值、提高分辨率上限。
- **自动纠偏**：页面拍歪了不用手动转图——按文本行方向估计倾角，≥ 0.8° 自动旋转摆正并重识别（见下文实测：倾斜 3.5° 时错字率从 41% 回到 3%）。
- **自动裁白边**：内容只占页面一小块（典型如「微信图片转 PDF」把截图塞进 A4 纸一角），先裁到内容包围盒再识别，不会因为文字在整页里太小而一行都认不出。
- **导出保留原页面**（默认开启）：白边裁剪/纠偏只用于识别，导出的双层 PDF、SVG、HTML、预览仍保持原页面尺寸，文字层坐标精确映射回原图位置；想输出裁剪后的小图，界面取消勾选「导出保留原页面」或命令行加 `--crop-output`。
- **输出**（可单独勾选）：
  | 格式 | 说明 | 适用场景 |
  | --- | --- | --- |
  | 双层 PDF | 图像层 + 隐形文字层，可搜索、可复制、可被阅读器朗读 | 归档、检索、OA 系统入库 |
  | SVG 图片 | 图片里嵌一层透明 `<text>`，浏览器里能框选复制 | 想"发一张图但文字要能复制" |
  | HTML 图片 | 单文件页面，带"复制全文"按钮 | 分享、汇报 |
  | TXT / Markdown | 版面重建后的分段文本 | 二次编辑、进知识库 |
  | JSON | 每个文本框的坐标、置信度、分行文本 | 二次开发、质检 |
  | Excel（.xlsx） | 自动还原表格的行列并写成工作表（首行加粗、细边框、自动列宽、冻结首行） | 报价单、设备清单、统计报表转录入 |
- **表格转 Excel**：不需要第二个模型，直接从文本框的行列结构还原网格；有框线的规整表格效果最好，TXT 输出里表格也保留制表符分隔，可整块粘进 Excel。
- **跨页表格拼接**：多页 PDF 里被分页切断的同一张表会自动接回一个工作表（判据见下文），重复表头只留一份、"第 2 页/共 5 页"这类页脚噪声行会被丢掉。
- **截图监听**：开一个常驻通道，之后每张截图 / 每张复制到剪贴板的图片自动识别，结果直接出现在界面上；也可以监听一个文件夹，配合微信、QQ、下载目录的截屏保存位置使用。
- **免安装单文件版**：用 PyInstaller 打成单个可执行文件，同事的电脑不需要装 Python、不需要联网，双击打开就是同一个界面。
- **版面重建**：自动识别双栏排版、表格行、标题与段落边界，不是简单按坐标拼接；表格区域会单独按行列输出，不会被"分栏"逻辑切碎。
- **隐私**：默认只监听 `127.0.0.1`，不上传、不埋点、不联网校验授权。

## 下载（免安装）

不想装 Python 的直接下载现成版本：[Releases](https://github.com/AI-ZH/local-ocr-studio/releases)

- `ocrstudio-windows.zip` → 解压得到 `ocrstudio.exe`，双击即打开本地界面（首次启动会解压自身，稍慢几秒）
- `ocrstudio-linux.zip` → 解压 `chmod +x ocrstudio` 后运行

单文件里已经含 OCR 模型，**不需要联网、不需要装 Python**，拷进内网机器也能直接用。
Windows 版由 GitHub Actions 在真实 Windows 上构建并跑过一次识别冒烟测试。

## 快速开始

```bash
git clone https://github.com/AI-ZH/local-ocr-studio.git
cd local-ocr-studio

python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -r requirements.txt

# 打开图形界面（默认 http://127.0.0.1:8765 并自动开浏览器）
python -m ocrstudio serve
```

也可以用命令行批处理：

```bash
# 单文件，导出全部格式
python -m ocrstudio report.pdf -o out

# 整个目录批量，手写模式 + 2 倍放大，最后打包
python -m ocrstudio ./scans -o out --mode handwrite --upscale 1.5 --zip

# 只要文本，PDF 用 300 DPI 渲染
python -m ocrstudio scan.pdf -o out --format txt --dpi 300
```

安装为命令后可以直接用 `ocrstudio`：

```bash
pip install -e .
ocrstudio serve --port 8765
```

### 截图监听（截图即识别）

```bash
# 监听剪贴板：截图（Ctrl+Shift+S / QQ、微信截图）或复制图片后自动识别
ocrstudio watch --clipboard

# 监听文件夹：截图工具默认保存到某个目录时，盯着它就行
ocrstudio watch --dir ~/Pictures/截图 -o out

# 顺便把识别出的文字直接写回剪贴板，直接 Ctrl+V 就能用
ocrstudio watch --clipboard --copy --format txt
```

界面里也有开关：左侧「截图监听」卡片选剪贴板或文件夹，点「开始监听」，
之后新截图会自动识别并跳到结果页，不用再点「开始识别」。

![截图监听开关](docs/screenshots/ui-watch.png)

### 合并单元格（跨行 / 跨列）

有框线的表（扫描件、PDF 报表、截图里的表格基本都是）直接**读网格线**：
两条线之间的线段如果没画出来，那两个格子就是同一个合并单元格。
判断依据是"这条线在这段区间上到底有没有像素"，不是"文字是不是居中在中间"——
后者在真实文档上误判率很高，宁可漏也不猜。

还原结果同时写进 Excel：合并区域会在 xlsx 里生成真正的合并单元格（值放左上角），
JSON 里的 `tables[].merges` 是 1 基的 `(起始行, 起始列, 跨行数, 跨列数)`。

![合并单元格还原效果](docs/screenshots/merged-cell.png)

**没有框线的表**（Word 导出、网页截图、排版干净的 PDF）没有线可读，只能看文字位置：
如果某格的文字中心正好落在"跨若干列/行的区间中点"上，而它自己那一列的中点明显偏离，
就判为跨列（行）合并。三条硬约束保证不会乱猜：

- 被跨的邻格必须是空的（绝不盖掉已有数据）；
- 偏差要足够小：≤ min(12% 区间宽, 0.6 字高)；
- 文字不能几乎铺满整个跨度（那本来就是这一段的文字）。

![无框线表格的合并还原](docs/screenshots/merged-cell-borderless.png)

上图是上面那张无框线表跑出来的结构：表头"金额(元)"横跨单价、金额两列，
"办公设备"竖跨两行，导出的 xlsx 里就是真正的合并单元格 `E1:F1`、`A2:A3`。

不想让它推断（比如表里有大量居中的短标题，容易被误判）就关掉：命令行加
`--no-guess-merges`，界面里取消勾选"还原合并单元格"。关掉后只保留行列结构。

### 跨页表格是怎么接的

同一张表被分页切开时，靠四个条件同时成立才合并（缺一个就断开，宁漏不错）：

| 条件 | 判据 |
| --- | --- |
| 位置 | 上一页的表贴到页面底部（表尾距底边 < 22% 页高），下一页的表从顶部开始（< 25% 页高） |
| 列数 | 两段列数相同 |
| 列对齐 | 按页宽归一化后，每列左右边界偏差 < 3.5% 页宽 |
| 表头 | 两段表头一致（下一页没重复表头时也允许合并） |

合并时重复表头只保留第一份，"续表"、页码、"第 2 页 / 共 5 页"会作为分页噪声丢掉。
工作表名会带上页码范围（如 `表1（第1-2页）`）并高亮标签页，方便回头核对原页。不想合并就加 `--no-stitch`。

### 单文件版（给不装 Python 的同事）

```bash
pip install pyinstaller
python packaging/build.py          # 产物在 dist/ocrstudio.exe（Windows）
```

双击产物即启动本地界面；也可在命令行当 CLI 用：`ocrstudio report.pdf -o out`。
体积约 130–160 MB（内含 ONNX Runtime、OpenCV 与 OCR 模型），属正常范围。
Windows 需要在 Windows 上打包，macOS 需要 macOS，交叉编译不可行；
GitHub Actions 的打包配置见 `.github/workflows/build.yml`：Windows 与 Linux 由 CI 自动出包并跑冒烟识别，
另有一个 Windows 剪贴板端到端作业（往剪贴板塞图 → 监听 → OCR → 回写 → 回读校验）。
macOS 目标已注释掉——需要 macOS 版时，直接在自己 Mac 上 `python packaging/build.py`。

Windows 用户可双击 `scripts/start.bat`，macOS / Linux 用 `./scripts/start.sh`（首次会自动建虚拟环境并装依赖）。

## 真的离线吗

- **模型随包分发**：`pip install rapidocr` 时，PP-OCRv6 的检测/识别/方向分类三个 ONNX 模型（约 31 MB）已经装进
  `site-packages/rapidocr/models/`，**运行阶段不下载任何东西**。
- **只提供随包自带的 `small` 模型**：RapidOCR 的 `tiny` / `medium` 需要运行时从 modelscope 下载，v0.2.5 起
  已从界面和命令行移除；语言也只保留同一份多语种权重覆盖的 `ch` / `en` / `japan` / `chinese_cht`。
  要换自备 ONNX 模型，用 `--model-dir <目录>` 指向本地模型文件即可（同样不联网）。
- **安装阶段需要一次联网**：pip 装依赖。离线机器可以先在有网机器上 `pip download -r requirements.txt -d wheelhouse`，
  再把 `wheelhouse` 和仓库一起拷过去 `pip install --no-index --find-links=wheelhouse -r requirements.txt`。
- **没有任何云端调用**：代码里不存在 OCR API 客户端，也不做许可证联网校验。
- 想彻底确认？拔掉网线跑一遍 `--format txt`，能出结果就是真的离线。

## 技术选型

| 环节 | 选择 | 原因 |
| --- | --- | --- |
| 识别引擎 | **PP-OCRv6**（RapidOCR + ONNXRuntime） | 中文印刷体与手写体综合表现最好的一档开源模型；ONNX 部署，无需 PaddlePaddle 全套依赖，CPU 十几秒一页 |
| PDF 渲染 | pypdfium2 | 速度快、协议干净（Apache/BSD），避开 AGPL 的 PyMuPDF |
| 双层 PDF | ReportLab + pypdf | 能精确控制文字层的不可见渲染模式（render mode 3）与字距缩放，文字层与图像框严格贴合 |
| Web | FastAPI + 原生 JS | 单页、零构建、不引 CDN，离线环境也能正常渲染 |

**为什么文字层"看不见但选得中"？** PDF 里每个字符用 `Tr 3`（invisible text rendering mode）绘制，
视觉上完全透明，但阅读器的文字提取、搜索、朗读都会读到它；同时按文本框宽度做水平缩放（`Tz`），
让选中高亮正好落在图片对应的字上。

## 目录结构

```
ocrstudio/
├── config.py     # 四档识别模式参数、路径与环境变量
├── engine.py     # RapidOCR 封装：懒加载、枚举参数、预处理
├── layout.py     # 版面重建：分栏检测 → 行聚类 → 段落与表格行
├── pdf_io.py     # PDF 渲染 + 双层 PDF 生成（含中文字体探测）
├── export.py     # TXT / MD / JSON / SVG / HTML / XLSX 导出
├── table.py      # 表格行列重建 + Excel 写入
├── watch.py      # 剪贴板 / 文件夹监听（截图即识别）
├── pipeline.py   # 单文件处理编排
├── server.py     # 本地 Web 服务（任务队列 + 进度轮询 + 监听接口）
├── cli.py        # 命令行
└── web/          # 前端（index.html / app.js / style.css）

packaging/
├── launcher.py     # 打包入口（无参数时直接起本地界面）
├── ocrstudio.spec  # PyInstaller 配置（含模型与前端资源）
└── build.py        # 一键打包脚本
```

更细的设计说明见 [docs/架构说明.md](docs/架构说明.md)。

## 并发：多文件 / 多页同时跑

一批文件、或者一个几十页的 PDF，默认就会把 CPU 用满，不需要手动开多线程。

**并发数怎么定**：默认自动，`min(4, CPU 核数, 可用内存 ÷ 1.1GB)`——每个 worker 要加载
一份独立模型（实测常驻 ~0.9GB），4 核 8GB 的机器自动跑到 4 并发。想手动控制就加
`--workers N`，界面里也有「并发数」下拉框。

```bash
ocrstudio 批量目录/ -o out --workers 4     # 多文件并行
ocrstudio 报告.pdf -o out --workers 1      # 省内存：单引擎多线程
```

**一个重要的坑**：并发的单位是「引擎实例」，不是线程。onnxruntime 的一个会话被我们串行保护着，
同一个引擎开再多线程也只有一个在干活；而 4 个引擎如果各自仍按默认开 4 条 intra_op 线程，
16 条线程抢 4 个核反而比单线程还慢。所以引擎数一上去，每个引擎的线程数就自动收敛到
`CPU 核数 ÷ 并发数`。

实测（4 核 CPU / 8GB、A4 印刷体表格扫描、PP-OCRv6 small，预热后计时）：

| 场景 | 1 并发 | 4 并发 | 加速 |
| --- | --- | --- | --- |
| 单文件 12 页 PDF | 27.1s（2.26 s/页） | 18.5s（1.54 s/页） | 1.46× |
| 5 个文件共 7 页（Web 接口提交） | 11.6s | 7.6s | 1.53× |
| 6 张截图批量（命令行） | 6.6s | 4.4s | 1.5× |

结果和单线程**逐字节一致**（`ocr.txt` diff 为空），页序、表格拼接都不受并发影响。
加速比没到 4× 是正常的：单并发时 onnxruntime 已经用满 4 个核，并行带来的收益主要来自
排版分析、表格框线检测、图像预处理这些单线程环节，以及多文件时避免互相等待。

代价是内存：4 并发峰值约 3.5GB。内存紧张时把并发数调到 2 或 1 即可。

## 手写体怎么用

1. **保证纸是正的**：自动纠偏默认开启（`deskew=True`），拍歪了会自动摆正再识别，不用手动转图。
2. 模式切到「手写体」；字很小或拍得远，再把「放大倍数」调到 1.5。
3. 字迹淡、纸张发黄、有阴影 →「强力」模式（会自动做灰度化 + 自动对比度 + 锐化）。
4. 仍然识别不准，通常是**拍摄质量**问题而不是模型问题：正对拍摄、避免反光、单字高度不低于 40 像素。

实测（4 核 CPU、无 GPU）：

| 样本 | 模式 | 耗时 | 结果 |
| --- | --- | --- | --- |
| A4 印刷体扫描（220 DPI） | 自动 | ≈4.5 s/页 | 32 行 / 471 字，数字、英文、表格均正确 |
| 3 页 PDF（A4，220 DPI） | 自动 | ≈7.6 s/页 | 51 行 / 2239 字，双层 PDF 文字层可完整提取 |
| 手写笔记（1013×1280，正） | 自动 | ≈1.1 s | 21 行 / 217 字，字符错误率 0.92%（2 个字） |
| 同一张手写笔记，拍歪 3.5°~4° | 自动 | ≈1.7 s（多一遍识别） | 纠偏前 18%~41% → 纠偏后 2.3%~3.2% |
| 手写笔记照片（1024×1280，略歪 3.3°） | 自动 | ≈2 s | 平均置信度 0.88 → 0.96，跨行串字消失 |

手写样本的评测方法、逐项对比与被排除的做法见 [docs/手写体识别指南.md](docs/手写体识别指南.md)（指标为字符错误率 CER）。

手写体不是印刷体，别期待 100%。**能用的判断标准是"改起来比自己敲快"**——目前中文手写笔记基本达到这个水平。
进一步调参方法见 [docs/手写体识别指南.md](docs/手写体识别指南.md)。

## 常见问题

**Q：导出的 PDF 里数字/英文变成空白或方块？**
文字层会嵌入系统中文字体。请检查系统里是否有同时包含中文与 ASCII 的 TrueType 字体（Windows 微软雅黑、
macOS Songti、Linux 文泉驿/Arphic）。可用环境变量指定：

```bash
export OCRSTUDIO_PDF_FONT="/System/Library/Fonts/Supplemental/Songti.ttc"
```

程序会自动校验字体的数字/字母覆盖，不合格的字体不会用于文字层，最差情况退回 PDF 内置 CID 字体。

**Q：PDF 很慢？** 降低 `--dpi`（150–200 足够小字），或适当调大 `--workers`。DPI 每翻一倍，像素量是 4 倍。
（模型只有随包内置的 `small` 一档——`tiny` / `medium` 要运行时从 modelscope 下载，和完全离线冲突，v0.2.5 起已移除。）

**Q：PDF 里明明有字，为什么一行都识别不出来？**
多半是"大页面小内容"：例如微信把一张聊天截图导出成 PDF 时，截图被放在 A4 纸的一角，整页渲染 1819×2573 像素里墨迹只有 280×99，检测模型按长边缩到 800 像素后字只剩几个像素高。
v0.2.4 起默认开启「自动裁白边」（`Settings.trim_margins`）：墨迹包围盒面积不足整页 25% 时先裁到内容区域再识别，正常满版文档不受影响；想关闭用 `--no-trim` 或界面上的勾选框。

**Q：为什么导出的图片/PDF 好像被裁小了？怎么保留原图？**
v0.2.6 起默认「导出保留原页面」（`Settings.keep_original=True`，界面勾选框「导出保留原页面」）：识别仍然用裁剪+纠偏后的图保证准确率，但导出时把文本框坐标逆变换回原页面，输出图/双层 PDF/SVG/HTML 与原页面同尺寸（如果触发了纠偏，整页原图会按纠偏角度旋转摆正，但不裁剪）。
想恢复 v0.2.4 的行为（输出就是裁剪后的小图），界面取消勾选「导出保留原页面」，或命令行加 `--crop-output`。

**Q：能识别竖排/繁体吗？** 语言选项支持 `ch`（中英混排，默认）、`en`、`japan`、`chinese_cht`（繁体），
全部走随包内置的多语种 PP-OCRv6 模型，离线可用。`korean` 需要另外下载韩文识别模型，离线版不提供。
竖排效果依赖模型，建议配合「强力」模式自测。

**Q：有 GPU 会更快吗？** 支持 `--device cuda`，需要自行安装 `onnxruntime-gpu`。CPU 场景收益不大，一页 A4 已在 10 秒内。

**Q：结果存在哪？** 默认 `~/.cache/ocrstudio/jobs/<任务ID>/out/`（Windows 为 `%LOCALAPPDATA%\ocrstudio\jobs`），
可用 `OCRSTUDIO_WORKDIR` 改。任务 24 小时后自动清理。

## 局限（先说清楚）

- 表格只还原**规整**的：有框线的表能连合并单元格一起还原；没有框线、只靠留白对齐的表只还原行列，合并单元格会退化成"值放第一格"。
- 单元格内有多行文字时会把它们拼进同一格（换行保留）；手写填写的表格结构仍会退化。
- 跨页的同一张表会自动接回一张（见下节判断条件），但表格中间插了整页横排/分节、或两页之间夹了图时会断开——宁可断开也不错误合并。
- 复杂版式（多层嵌套表、财务年报那种）建议接 [PP-StructureV3](https://github.com/PaddlePaddle/PaddleOCR)。
- 不处理公式、乐谱、印章识别。
- 手写体精度取决于书写规范度与拍摄质量，草书/连笔大字仍会错。
- 双层 PDF 的文字不可见但**可被搜索**，这也是它的意义；若你要的是"图上直接显示可复制文字的浮层"，用 SVG/HTML 输出。

## Roadmap

- [x] 表格结构识别与 Excel 导出
- [x] 剪贴板 / 文件夹监听模式：截图即识别
- [x] PyInstaller 单文件发行版（免 Python 环境）
- [x] 跨页表格拼接（多页 PDF 自动接回）
- [x] 跨行/跨列合并单元格的还原（有框线读框线，无框线按文字位置推断）
- [x] 批量任务队列的并发调度（引擎池 + 页级任务并行）
- [x] 自动纠偏：拍歪的页面按文本行方向自动摆正再识别（手写体 CER 评测驱动）
- [x] 自动裁白边：截图被放进大页 PDF 时先裁到内容区域再识别；连续「标签：值」清单行各自成段
- [x] 导出保留原页面：裁白边/纠偏只用于识别，导出图片/PDF 尺寸与原页面一致且文字层对齐（可用 `--crop-output` 输出裁剪版）
- [ ] 可选的手写专用模型接入（如 TrOCR / 自训练模型）

## 开源协议

本项目采用 **MIT License**：随便用，商用、闭源集成、修改、再分发都行，只要保留版权声明与许可文本。

一句实话：MIT **不含专利条款**，即作者未就代码涉及的专利作出任何授权或承诺。如果你的场景对专利风险敏感
（大型企业采购、需要法务背书），建议先做一次专利检索，或改用 Apache-2.0——取舍分析见
[docs/为什么选择-MIT.md](docs/为什么选择-MIT.md)。

依赖与模型权重有各自的许可，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)；使用本项目即表示同时遵守这些许可。

## 致谢

- [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) —— PP-OCRv6 模型
- [RapidOCR](https://github.com/RapidAI/RapidOCR) —— 让 ONNX 部署变成一行 `pip install`
- [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) / [ReportLab](https://www.reportlab.com/) / [pypdf](https://github.com/py-pdf/pypdf) —— PDF 读写
- 所有把扫描件变成可搜索文本的人