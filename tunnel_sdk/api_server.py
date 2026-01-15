# tunnel_sdk/api_server.py
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query
from pydantic import BaseModel

from tunnel_sdk.manager import MultiCameraManager, CameraSpec
from tunnel_sdk.storage import StoragePolicy


# ---- CONFIG: update/add cameras here ----
CAMERA_SPECS = [
    CameraSpec(camera_id="lane1_camA", serial_hint="9390", name="hero13-A"),
    # CameraSpec(camera_id="lane1_camB", serial_hint="1234", name="hero13-B"),
]

CAPTURE_BASE_DIR = Path("captures")


class BatchResponse(BaseModel):
    ok: int
    failed: int
    manifest_path: str | None = None


class StartRecResponse(BaseModel):
    job_id: str
    baselines: dict[str, str]


def _build_manager() -> MultiCameraManager:
    storage = StoragePolicy(base_dir=CAPTURE_BASE_DIR)
    return MultiCameraManager(
        cameras=CAMERA_SPECS,
        storage=storage,
        concurrency=2,
        stagger_ms=200,
        retry_once_on_failure=True,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    mgr = _build_manager()
    app.state.mgr = mgr
    await mgr.connect_all()
    yield
    await mgr.disconnect_all()


app = FastAPI(title="Tunnel GoPro Control API", lifespan=lifespan)


@app.get("/health")
async def health():
    mgr: MultiCameraManager = app.state.mgr
    return {"status": "ok", "cameras": list(mgr._cams.keys())}


@app.post("/jobs/{job_id}/photo", response_model=BatchResponse)
async def job_photo(job_id: str, delete_from_camera: bool = True):
    mgr: MultiCameraManager = app.state.mgr
    res = await mgr.take_photos(job_id=job_id, delete_from_camera=delete_from_camera)
    manifest = CAPTURE_BASE_DIR / job_id / "manifest.json"
    return BatchResponse(ok=len(res.ok), failed=len(res.failed), manifest_path=str(manifest))


@app.post("/jobs/{job_id}/video", response_model=BatchResponse)
async def job_video(
    job_id: str,
    duration_s: float = Query(3.0, ge=0.2, le=120.0),
    delete_from_camera: bool = True,
):
    mgr: MultiCameraManager = app.state.mgr
    res = await mgr.record_videos(job_id=job_id, duration_s=duration_s, delete_from_camera=delete_from_camera)
    manifest = CAPTURE_BASE_DIR / job_id / "manifest.json"
    return BatchResponse(ok=len(res.ok), failed=len(res.failed), manifest_path=str(manifest))


# -------- Manual recording endpoints --------

@app.post("/jobs/{job_id}/video/start", response_model=StartRecResponse)
async def video_start(job_id: str):
    mgr: MultiCameraManager = app.state.mgr
    baselines = await mgr.start_recording(job_id=job_id)
    return StartRecResponse(job_id=job_id, baselines=baselines)


@app.post("/jobs/{job_id}/video/stop", response_model=BatchResponse)
async def video_stop(job_id: str, delete_from_camera: bool = True):
    mgr: MultiCameraManager = app.state.mgr

    # safety: ensure job matches active job (if any)
    active = getattr(mgr, "_recording_job", None)
    if active not in (None, job_id):
        return BatchResponse(ok=0, failed=1, manifest_path=None)

    res = await mgr.stop_recording(delete_from_camera=delete_from_camera)
    manifest = CAPTURE_BASE_DIR / job_id / "manifest.json"
    return BatchResponse(ok=len(res.ok), failed=len(res.failed), manifest_path=str(manifest))
