# tunnel_sdk/workflows.py
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from .camera import TunnelGoProCamera
from .errors import CameraCommandError
from .storage import StoragePolicy


@dataclass(frozen=True)
class WorkflowResult:
    job_id: str
    camera_id: str
    kind: str  # "photo" or "video"
    media_on_camera: str
    local_path: Path
    bytes_written: int


@dataclass(frozen=True)
class VideoStartResult:
    job_id: str
    camera_id: str
    started: bool
    baseline_last: str | None  # last_captured before recording started


@dataclass(frozen=True)
class VideoStopResult:
    job_id: str
    camera_id: str
    media_on_camera: str
    local_path: Path
    bytes_written: int


def _ext(path: str) -> str:
    return Path(path).suffix.lower()


async def _baseline_last(cam: TunnelGoProCamera) -> str | None:
    try:
        return (await cam.get_last_captured()).camera_file
    except Exception:
        return None


async def _offload_new_media(
    *,
    cam: TunnelGoProCamera,
    previous: str | None,
    timeout_s: float,
    storage: StoragePolicy,
    job_id: str,
    camera_id: str,
    kind: str,
    expected_ext: str,
    delete_from_camera: bool,
) -> WorkflowResult:
    media = await cam.wait_for_last_captured(timeout_s=timeout_s, poll_s=0.5, previous=previous)

    if expected_ext and _ext(media.camera_file) != expected_ext:
        raise CameraCommandError(f"[{cam.name}] Expected {expected_ext} for {kind}, got {media.camera_file}")

    filename = Path(media.camera_file).name
    out_path = storage.make_path(job_id=job_id, camera_id=camera_id, kind=kind, filename=filename)

    dl = await cam.download(media=media, local_file=out_path)
    size = dl.local_file.stat().st_size

    if delete_from_camera:
        await cam.delete(media=media)

    return WorkflowResult(
        job_id=job_id,
        camera_id=camera_id,
        kind=kind,
        media_on_camera=media.camera_file,
        local_path=dl.local_file,
        bytes_written=size,
    )


async def take_photo_workflow(
    *,
    cam: TunnelGoProCamera,
    job_id: str,
    camera_id: str,
    storage: StoragePolicy,
    delete_from_camera: bool = True,
) -> WorkflowResult:
    """
    Deterministic tunnel photo:
      - force photo preset
      - wait ready
      - baseline last_captured
      - safe shutter start
      - settle delay
      - wait for new last_captured
      - assert JPG
      - download + delete
    """
    await cam.set_photo_mode()
    await cam.wait_until_ready(timeout_s=20.0, poll_s=0.5)

    previous = await _baseline_last(cam)

    await cam.safe_shutter_start(pause_preview=True, preview_pause_s=0.4)
    await cam.wait_after_shutter(min_delay_s=1.2)

    return await _offload_new_media(
        cam=cam,
        previous=previous,
        timeout_s=45.0,
        storage=storage,
        job_id=job_id,
        camera_id=camera_id,
        kind="photo",
        expected_ext=".jpg",
        delete_from_camera=delete_from_camera,
    )


async def start_video_workflow(
    *,
    cam: TunnelGoProCamera,
    job_id: str,
    camera_id: str,
) -> VideoStartResult:
    """
    Start recording NOW (no predefined duration).
    We return baseline_last so the manager can later detect the new MP4 on stop.
    """
    await cam.set_video_mode()
    await cam.wait_until_ready(timeout_s=25.0, poll_s=0.5)

    baseline = await _baseline_last(cam)

    # Start recording (safe shutter start handles preview pause + recovery retry)
    await cam.safe_shutter_start(pause_preview=True, preview_pause_s=0.4)
    await cam.wait_after_shutter(min_delay_s=0.2)

    return VideoStartResult(job_id=job_id, camera_id=camera_id, started=True, baseline_last=baseline)


async def stop_video_workflow(
    *,
    cam: TunnelGoProCamera,
    job_id: str,
    camera_id: str,
    storage: StoragePolicy,
    baseline_last: str | None,
    delete_from_camera: bool = True,
) -> VideoStopResult:
    """
    Stop recording NOW and offload the resulting MP4.
    """
    # Stop recording
    await cam.shutter_stop_raw()

    # allow finalize
    await cam.wait_until_ready(timeout_s=45.0, poll_s=0.5)
    await cam.wait_after_shutter(min_delay_s=1.5)

    res = await _offload_new_media(
        cam=cam,
        previous=baseline_last,
        timeout_s=120.0,   # MP4 finalize can be slow
        storage=storage,
        job_id=job_id,
        camera_id=camera_id,
        kind="video",
        expected_ext=".mp4",
        delete_from_camera=delete_from_camera,
    )

    return VideoStopResult(
        job_id=job_id,
        camera_id=camera_id,
        media_on_camera=res.media_on_camera,
        local_path=res.local_path,
        bytes_written=res.bytes_written,
    )
