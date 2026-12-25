"""FastAPI app: one page, a small JSON API, and clip files. All routes need login."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth, config, download, pipeline
from .jobs import JobStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("shorts")

JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")
CLIP_ID_RE = re.compile(r"^clip\d{1,3}$")

# Routes a stranger may open. Everything else needs the session cookie.
PUBLIC_PATHS = {"/login", "/healthz"}

store = JobStore()
executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clip-job")

app = FastAPI(title="Shorts Clipper", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(auth.router)
app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS:
        return await call_next(request)
    if path.startswith("/static/"):
        response = await call_next(request)
        # Let browsers keep static files, but always check for a newer copy.
        response.headers["Cache-Control"] = "no-cache"
        return response
    if auth.is_logged_in(request):
        return await call_next(request)
    # Clip file links are opened by the browser directly: send them to the login page.
    if path.startswith("/api/jobs/") and "/clips/" in path:
        return RedirectResponse("/login", status_code=303)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "Please log in first."}, status_code=401)
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True, "login_ready": auth.is_configured()}


@app.get("/")
def index(request: Request) -> FileResponse:
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


class JobRequest(BaseModel):
    url: str = ""


@app.post("/api/jobs")
def create_job(request: JobRequest) -> dict:
    try:
        url = download.normalize_url(request.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    job_id = store.create(url)
    executor.submit(pipeline.run_job, store, job_id, url)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="This job was not found. Start a new one.")
    return job


def _resolve_clip(job_id: str, clip_id: str) -> tuple[Path, dict]:
    if not JOB_ID_RE.fullmatch(job_id) or not CLIP_ID_RE.fullmatch(clip_id):
        raise HTTPException(status_code=404, detail="Clip not found.")
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="This job was not found. Start a new one.")
    clip = next((c for c in job["clips"] if c["id"] == clip_id), None)
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found.")
    path = config.DATA_DIR / job_id / clip_id / f"short_{clip['index']:02d}.mp4"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The clip file is not ready yet.")
    return path, clip


@app.get("/api/jobs/{job_id}/clips/{clip_id}/video")
def clip_video(job_id: str, clip_id: str) -> FileResponse:
    path, _ = _resolve_clip(job_id, clip_id)
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/jobs/{job_id}/clips/{clip_id}/download")
def clip_download(job_id: str, clip_id: str) -> FileResponse:
    path, clip = _resolve_clip(job_id, clip_id)
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"short_{clip['index']:02d}.mp4",
        content_disposition_type="attachment",
    )


if auth.config_problem():
    log.warning("Login is not ready: %s", auth.config_problem())
