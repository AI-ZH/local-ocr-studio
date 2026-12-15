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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import MODE_LABELS, MODEL_SIZES, Settings, VERSION, web_dir, work_root
from .export import DocResult
from .pipeline import preview_jpeg, process_file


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
                    "chars": len(f.doc.text) if f.doc else 0,
                    "elapse": round(f.doc.elapse, 2) if f.doc else 0,
                    "outputs": sorted({Path(p).suffix.lstrip(".").lower() for p in f.outputs.values()}),
                }
            )
        return {"id": job.id, "state": job.state, "message": job.message, "files": files}


def _run_job(job: Job) -> None:
    with job.lock:
        job.state = "running"
    for idx, jf in enumerate(job.files):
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
    with job.lock:
        failed = any(f.state == "error" for f in job.files)
        job.state = "error" if failed and all(f.state == "error" for f in job.files) else "done"
        job.message = "识别结束"


# ---------------------------------------------------------------------- #
# Web 应用
# ---------------------------------------------------------------------- #
def create_app() -> FastAPI:
    app = FastAPI(title="Local OCR Studio", version=VERSION, docs_url="/api/docs")

    static_dir = web_dir()
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        page = static_dir / "index.html"
        if not page.exists():
            raise HTTPException(500, "找不到前端文件 web/index.html")
        return HTMLResponse(page.read_text(encoding="utf-8"))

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
        formats: str = Form("pdf,svg,html,txt,md,json"),
    ) -> JSONResponse:
        if not files:
            raise HTTPException(400, "没有收到文件")
        _cleanup_old_jobs()

        chosen = {x.strip().lower() for x in formats.split(",") if x.strip()}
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
        )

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
    def download(job_id: str, fi: int, fmt: str, page: int | None = None) -> FileResponse:
        jf = _job_file(job_id, fi)
        if not jf.outputs:
            raise HTTPException(409, "该文件还没有可下载的结果")
        fmt = fmt.lower().lstrip(".")
        candidates = {k: v for k, v in jf.outputs.items() if k.split("_")[0].lstrip(".") == fmt}
        if not candidates:
            raise HTTPException(404, f"没有 {fmt} 格式的结果")
        if page is not None and len(candidates) > 1:
            key = f"svg_p{page}" if f"svg_p{page}" in candidates else list(candidates)[0]
        else:
            key = list(candidates)[0]
        path = Path(candidates[key])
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
        job = JOBS.pop(job_id, None)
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