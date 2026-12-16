"""本地 Web 服务：只在 127.0.0.1 监听，文件不出本机。

启动：python -m ocrstudio serve    （或 ocrstudio serve --port 8765）
"""

from __future__ import annotations

import argparse
import io
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import MODE_LABELS, MODEL_SIZES, Settings, VERSION, web_dir, work_root
from .export import DocResult
from .pipeline import preview_jpeg, process_file
from .scheduler import auto_workers, cpu_count, get_scheduler, shutdown_all
from .watch import ClipboardWatcher, FolderWatcher


# ---------------------------------------------------------------------- #
# 任务模型
# ---------------------------------------------------------------------- #
@dataclass
class JobFile:
    name: str
    path: Path
    state: str = "pending"          # pending / running / done / error
    message: str = ""
    done_pages: int = 0
    total_pages: int = 0
    doc: Optional[DocResult] = None
    outputs: dict[str, str] = field(default_factory=dict)


@dataclass
class Job:
    id: str
    dir: Path
    settings: Settings
    files: list[JobFile]
    state: str = "queued"           # queued / running / done / error
    created: float = field(default_factory=time.time)
    message: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()

# 截图监听（一次只允许一个监听任务）
WATCH: dict = {
    "thread": None,
    "stop": threading.Event(),
    "source": None,
    "path": None,
    "latest_job": None,
    "count": 0,
    "error": None,
}
WATCH_LOCK = threading.Lock()


def _to_int(value, default: int = 0) -> int:
    """表单字段都是字符串，坏值不能把整次上传打回 422。"""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _cleanup_old_jobs(max_age_hours: float = 24.0) -> None:
    now = time.time()
    with JOBS_LOCK:
        stale = [jid for jid, job in JOBS.items() if now - job.created > max_age_hours * 3600]
        for jid in stale:
            job = JOBS.pop(jid)
            shutil.rmtree(job.dir, ignore_errors=True)


def _snapshot(job: Job) -> dict:
    with job.lock:
        files = []
        for f in job.files:
            files.append(
                {
                    "name": f.name,
                    "state": f.state,
                    "message": f.message,
                    "done_pages": f.done_pages,
                    "total_pages": f.total_pages,
                    "pages": f.doc.page_count if f.doc else 0,
                    "boxes": f.doc.box_count if f.doc else 0,
                    "tables": f.doc.table_count if f.doc else 0,
                    "chars": len(f.doc.text) if f.doc else 0,
                    "elapse": round(f.doc.elapse, 2) if f.doc else 0,
                    "outputs": sorted({Path(p).suffix.lstrip(".").lower() for p in f.outputs.values()}),
                }
            )
        return {"id": job.id, "state": job.state, "message": job.message, "files": files}


def _run_job(job: Job) -> None:
    """跑完一个任务里的所有文件。

    文件之间并行（每个文件一个线程），每页的 OCR 再交给共享引擎池（scheduler.py）——
    所以"3 个 PDF 共 12 页"能同时压满 CPU，而不是一个文件接一个文件地排队。
    """
    with job.lock:
        job.state = "running"

    def _one(item: tuple[int, JobFile]) -> None:
        idx, jf = item
        with job.lock:
            jf.state = "running"
            jf.message = "正在加载模型/解析文件"
        try:
            out_dir = job.dir / "out" / f"{idx:02d}_{Path(jf.name).stem}"

            def _progress(done: int, total: int, msg: str, _jf: JobFile = jf) -> None:
                with job.lock:
                    _jf.done_pages = done
                    _jf.total_pages = total
                    _jf.message = msg

            doc, outputs = process_file(jf.path, job.settings, out_dir, progress=_progress)
            with job.lock:
                jf.doc = doc
                jf.outputs = outputs
                jf.state = "done"
                jf.message = "完成"
                jf.done_pages = doc.page_count
                jf.total_pages = doc.page_count
        except Exception as exc:  # noqa: BLE001
            with job.lock:
                jf.state = "error"
                jf.message = f"{type(exc).__name__}: {exc}"

    items = list(enumerate(job.files))
    workers = min(len(items), get_scheduler(job.settings).workers) if items else 1
    if workers <= 1:
        for item in items:
            _one(item)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ocr-file") as pool:
            list(pool.map(_one, items))

    with job.lock:
        failed = any(f.state == "error" for f in job.files)
        job.state = "error" if failed and all(f.state == "error" for f in job.files) else "done"
        job.message = "识别结束"


def _new_job(files: list[tuple[str, Path]], settings: Settings) -> Job:
    job_id = uuid.uuid4().hex[:12]
    job_dir = work_root() / job_id
    job_files: list[JobFile] = []
    for name, src in files:
        dest = job_dir / "in" / f"{len(job_files):02d}_{name}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        job_files.append(JobFile(name=name, path=dest))
    job = Job(id=job_id, dir=job_dir, settings=settings, files=job_files)
    with JOBS_LOCK:
        JOBS[job_id] = job
    return job


def _watch_worker(source, settings: Settings, stop: threading.Event) -> None:
    from datetime import datetime

    from PIL import Image

    interval = 1.0
    while not stop.is_set():
        try:
            item = source.poll()
        except Exception as exc:  # noqa: BLE001
            WATCH["error"] = f"{type(exc).__name__}: {exc}"
            item = None
        if item is None:
            if isinstance(source, ClipboardWatcher) and getattr(source, "error", None):
                WATCH["error"] = source.error
            stop.wait(interval)
            continue

        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            if isinstance(item, Path):
                job = _new_job([(item.name, item)], settings)
            else:
                tmp = work_root() / "_watch" / f"capture-{stamp}.png"
                tmp.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(item, Image.Image):
                    item.convert("RGB").save(tmp)
                job = _new_job([(f"clipboard-{stamp}.png", tmp)], settings)
                tmp.unlink(missing_ok=True)  # _new_job 已复制一份到任务目录，临时文件不再保留
            if stop.is_set():
                break
            _run_job(job)
            with WATCH_LOCK:
                WATCH["latest_job"] = job.id
                WATCH["count"] = int(WATCH["count"]) + 1
                WATCH["error"] = None
        except Exception as exc:  # noqa: BLE001
            with WATCH_LOCK:
                WATCH["error"] = f"{type(exc).__name__}: {exc}"
    with WATCH_LOCK:
        # 只有"当前仍在用的监听"才清状态，避免旧线程退出时把新开的监听状态抹掉
        if WATCH.get("stop") is stop:
            WATCH["source"] = None


def _select_output(outputs: dict[str, str], fmt: str, page: int | None = None) -> str | None:
    """从导出文件表里挑出要下载的那个文件。

    多页文档的 SVG 是逐页拆开的（svg_p1 / svg_p2 …），`page` 为 1 基页码；
    没指定页码时退回第一份。
    """
    fmt = fmt.lower().lstrip(".")
    candidates = {k: v for k, v in outputs.items() if k.split("_")[0].lstrip(".") == fmt}
    if not candidates:
        return None
    if page is not None and len(candidates) > 1:
        key = f"svg_p{page}" if f"svg_p{page}" in candidates else next(iter(candidates))
    else:
        key = next(iter(candidates))
    return candidates[key]


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    shutdown_all()


# ---------------------------------------------------------------------- #
# Web 应用
# ---------------------------------------------------------------------- #
def create_app() -> FastAPI:
    app = FastAPI(title="Local OCR Studio", version=VERSION, docs_url="/api/docs", lifespan=_lifespan)

    @app.middleware("http")
    async def _no_cache_static(request, call_next):
        response = await call_next(request)
        # 静态文件必须每次向服务端确认（ETag/Last-Modified），否则换了新版本浏览器还在用旧 JS
        if request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    static_dir = web_dir()
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        page = static_dir / "index.html"
        if not page.exists():
            raise HTTPException(500, "找不到前端文件 web/index.html")
        html = page.read_text(encoding="utf-8").replace("__VERSION__", VERSION)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/api/health")
    def health() -> dict:
        import importlib.metadata as md

        try:
            engine_version = md.version("rapidocr")
        except Exception:
            engine_version = "unknown"
        return {
            "ok": True,
            "version": VERSION,
            "engine": "PP-OCRv6 (ONNXRuntime)",
            "engine_package": f"rapidocr {engine_version}",
            "offline": True,
            "modes": MODE_LABELS,
            "model_sizes": list(MODEL_SIZES),
            "cpu_count": cpu_count(),
            "auto_workers": auto_workers(),
        }

    @app.post("/api/jobs")
    async def create_job(
        files: list[UploadFile],
        mode: str = Form("auto"),
        dpi: int = Form(220),
        upscale: float = Form(1.0),
        model: str = Form("small"),
        lang: str = Form("ch"),
        device: str = Form("cpu"),
        formats: str = Form("pdf,svg,html,txt,md,json,xlsx"),
        stitch: str = Form("1"),
        guess_merges: str = Form("1"),
        deskew: str = Form("1"),
        trim: str = Form("1"),
        keep_original: str = Form("1"),
        workers: str = Form("0"),
    ) -> JSONResponse:
        if not files:
            raise HTTPException(400, "没有收到文件")
        _cleanup_old_jobs()

        chosen = {x.strip().lower() for x in formats.split(",") if x.strip()}
        try:
            settings = Settings(
                mode=mode,
                dpi=dpi,
                upscale=upscale,
                model_size=model,
                lang=lang,
                device=device,
                export_pdf="pdf" in chosen,
                export_svg="svg" in chosen,
                export_html="html" in chosen,
                export_txt="txt" in chosen,
                export_md="md" in chosen,
                export_json="json" in chosen,
                export_xlsx="xlsx" in chosen,
                stitch_tables=str(stitch).lower() not in {"0", "false", ""},
                guess_merges=str(guess_merges).lower() not in {"0", "false", ""},
                deskew=str(deskew).lower() not in {"0", "false", ""},
                trim_margins=str(trim).lower() not in {"0", "false", ""},
                keep_original=str(keep_original).lower() not in {"0", "false", ""},
                workers=_to_int(workers),
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc

        job_id = uuid.uuid4().hex[:12]
        job_dir = work_root() / job_id
        (job_dir / "in").mkdir(parents=True, exist_ok=True)

        job_files: list[JobFile] = []
        for upload in files:
            safe_name = Path(upload.filename or "upload").name
            dest = job_dir / "in" / f"{len(job_files):02d}_{safe_name}"
            with open(dest, "wb") as fh:
                shutil.copyfileobj(upload.file, fh)
            job_files.append(JobFile(name=safe_name, path=dest))

        job = Job(id=job_id, dir=job_dir, settings=settings, files=job_files)
        with JOBS_LOCK:
            JOBS[job_id] = job

        threading.Thread(target=_run_job, args=(job,), daemon=True).start()
        return JSONResponse({"job_id": job_id})

    @app.post("/api/watch")
    def start_watch(payload: dict) -> dict:
        with WATCH_LOCK:
            thread_alive = bool(WATCH["thread"] and WATCH["thread"].is_alive())
            stopping = bool(WATCH["thread"] and getattr(WATCH.get("stop"), "is_set", lambda: False)())
            if thread_alive and not stopping:
                return {"ok": False, "message": "监听已在运行"}
            source_type = (payload.get("source") or "clipboard").lower()
            try:
                settings = Settings(
                    mode=payload.get("mode", "auto"),
                    dpi=_to_int(payload.get("dpi", 220), 220),
                    upscale=float(payload.get("upscale", 1.0)),
                    model_size=payload.get("model", "small"),
                    lang=payload.get("lang", "ch"),
                    deskew=bool(payload.get("deskew", True)),
                    trim_margins=bool(payload.get("trim", True)),
                    keep_original=bool(payload.get("keep_original", True)),
                )
            except (ValueError, TypeError) as exc:
                raise HTTPException(400, str(exc)) from exc
            if source_type == "dir":
                path = Path(payload.get("path") or "").expanduser()
                if not path.is_dir():
                    raise HTTPException(400, f"目录不存在：{path}")
                source = FolderWatcher(path)
                WATCH["path"] = str(path)
            else:
                source = ClipboardWatcher()
                WATCH["path"] = None
            WATCH["stop"] = threading.Event()
            WATCH["source"] = source_type
            WATCH["error"] = None
            WATCH["count"] = 0
            thread = threading.Thread(
                target=_watch_worker, args=(source, settings, WATCH["stop"]), daemon=True
            )
            WATCH["thread"] = thread
            thread.start()
        return {"ok": True}

    @app.delete("/api/watch")
    def stop_watch() -> dict:
        with WATCH_LOCK:
            WATCH["stop"].set()
            WATCH["source"] = None
        return {"ok": True}

    @app.get("/api/watch")
    def watch_status() -> dict:
        thread = WATCH["thread"]
        return {
            "running": bool(thread and thread.is_alive() and WATCH["source"]),
            "source": WATCH["source"],
            "path": WATCH["path"],
            "latest_job": WATCH["latest_job"],
            "count": int(WATCH["count"]),
            "error": WATCH["error"],
        }

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "任务不存在或已过期")
        return _snapshot(job)

    @app.get("/api/jobs/{job_id}/files/{fi}/pages/{pi}/preview.jpg")
    def page_preview(job_id: str, fi: int, pi: int) -> Response:
        page = _page(job_id, fi, pi)
        return Response(content=preview_jpeg(page), media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/files/{fi}/pages/{pi}/boxes.json")
    def page_boxes(job_id: str, fi: int, pi: int) -> dict:
        page = _page(job_id, fi, pi)
        return {
            "index": page.index,
            "width": page.width,
            "height": page.height,
            "text": page.text,
            "boxes": [b.to_dict() for b in page.boxes],
        }

    @app.get("/api/jobs/{job_id}/files/{fi}/text")
    def file_text(job_id: str, fi: int) -> dict:
        jf = _job_file(job_id, fi)
        if not jf.doc:
            raise HTTPException(409, "该文件尚未识别完成")
        return {
            "name": jf.name,
            "text": jf.doc.text,
            "pages": [
                {"index": p.index, "text": p.text, "width": p.width, "height": p.height}
                for p in jf.doc.pages
            ],
        }

    @app.get("/api/jobs/{job_id}/files/{fi}/download/{fmt}")
    def download(job_id: str, fi: int, fmt: str, page: Optional[int] = None) -> FileResponse:
        jf = _job_file(job_id, fi)
        if not jf.outputs:
            raise HTTPException(409, "该文件还没有可下载的结果")
        chosen_path = _select_output(jf.outputs, fmt, page)
        if chosen_path is None:
            raise HTTPException(404, f"没有 {fmt} 格式的结果")
        path = Path(chosen_path)
        if not path.exists():
            raise HTTPException(404, "结果文件已丢失")
        return FileResponse(path, filename=path.name)

    @app.get("/api/jobs/{job_id}/zip")
    def download_zip(job_id: str) -> Response:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "任务不存在或已过期")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in (job.dir / "out").rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(job.dir / "out"))
        buf.seek(0)
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="ocr-{job_id}.zip"'},
        )

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str) -> dict:
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job and job.state in ("queued", "running"):
                raise HTTPException(409, "任务正在识别中，请等待完成后再删除")
            JOBS.pop(job_id, None)
        if job:
            shutil.rmtree(job.dir, ignore_errors=True)
        return {"ok": True}

    # -------------------------------------------------- helpers
    def _job_file(job_id: str, fi: int) -> JobFile:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "任务不存在或已过期")
        if fi < 0 or fi >= len(job.files):
            raise HTTPException(404, "文件序号越界")
        return job.files[fi]

    def _page(job_id: str, fi: int, pi: int):
        jf = _job_file(job_id, fi)
        if not jf.doc:
            raise HTTPException(409, "该文件尚未识别完成")
        if pi < 0 or pi >= jf.doc.page_count:
            raise HTTPException(404, "页码越界")
        return jf.doc.pages[pi]

    return app


# ---------------------------------------------------------------------- #
# 启动
# ---------------------------------------------------------------------- #
def run_server(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ocrstudio serve", description="启动本地 Web 界面")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认只监听本机）")
    parser.add_argument("--port", type=int, default=8765, help="端口（默认 8765）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args(argv or [])

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    print(f"\n  Local OCR Studio {VERSION}")
    print(f"  打开浏览器访问：{url}")
    print(f"  结果目录：{work_root()}")
    print("  完全离线运行，文件不会离开本机。按 Ctrl+C 退出。\n")

    if not args.no_browser:
        threading.Timer(1.2, lambda: _open_browser(url)).start()

    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="warning")
    return 0


def _open_browser(url: str) -> None:
    import webbrowser

    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_server())