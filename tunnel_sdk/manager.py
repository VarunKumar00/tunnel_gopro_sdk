# tunnel_sdk/manager.py
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .camera import TunnelGoProCamera
from .storage import StoragePolicy


@dataclass(frozen=True)
class CameraSpec:
    camera_id: str
    serial_hint: str
    name: str


@dataclass(frozen=True)
class OkItem:
    camera_id: str
    local_path: str
    camera_file: str


@dataclass(frozen=True)
class FailItem:
    camera_id: str
    error: str


@dataclass(frozen=True)
class BatchResult:
    ok: List[OkItem]
    failed: List[FailItem]


class MultiCameraManager:
    def __init__(
        self,
        *,
        cameras: List[CameraSpec],
        storage: StoragePolicy,
        concurrency: int = 2,
        stagger_ms: int = 200,
        retry_once_on_failure: bool = True,
    ) -> None:
        self.storage = storage
        self.concurrency = max(1, concurrency)
        self.stagger_ms = max(0, stagger_ms)
        self.retry_once_on_failure = retry_once_on_failure

        self._cams: Dict[str, TunnelGoProCamera] = {
            c.camera_id: TunnelGoProCamera(name=c.name, serial_hint=c.serial_hint)
            for c in cameras
        }

        # manual recording session state
        self._recording_job: Optional[str] = None
        self._recording_baseline: Dict[str, str] = {}

    # ---- public accessors ----
    @property
    def cameras(self) -> Dict[str, TunnelGoProCamera]:
        return self._cams

    @property
    def camera_ids(self) -> List[str]:
        return list(self._cams.keys())

    # ---- connect/disconnect ----
    async def connect_all(self) -> None:
        sem = asyncio.Semaphore(self.concurrency)

        async def _one(cam_id: str, cam: TunnelGoProCamera, idx: int):
            await asyncio.sleep((self.stagger_ms / 1000.0) * idx)
            async with sem:
                await cam.connect()

        tasks = []
        for idx, (cam_id, cam) in enumerate(self._cams.items()):
            tasks.append(asyncio.create_task(_one(cam_id, cam, idx)))
        await asyncio.gather(*tasks)

    async def disconnect_all(self) -> None:
        for cam in self._cams.values():
            try:
                await cam.disconnect()
            except Exception:
                pass

    async def _run_all(
        self,
        fn: Callable[[str, TunnelGoProCamera], Awaitable[Any]],
    ) -> List[Any]:
        sem = asyncio.Semaphore(self.concurrency)

        async def _wrap(cam_id: str, cam: TunnelGoProCamera, idx: int):
            await asyncio.sleep((self.stagger_ms / 1000.0) * idx)
            async with sem:
                return await fn(cam_id, cam)

        tasks = []
        for idx, (cam_id, cam) in enumerate(self._cams.items()):
            tasks.append(asyncio.create_task(_wrap(cam_id, cam, idx)))
        return await asyncio.gather(*tasks, return_exceptions=True)
    
    def get_pc_ip_for_camera_link(self) -> str:
        """
        Returns the PC-side IP on the GoPro USB Ethernet link.
        Typical GoPro USB link is 172.23.190.x and camera is usually 172.23.190.51.
        We pick the IP that shares the same /24 as the camera IP.
        """
        import socket

        # If no cameras connected yet, fall back to generic local IP
        cam_ip = None
        try:
            first_cam = next(iter(self._cams.values()))
            cam_ip = first_cam.ip_address
        except Exception:
            pass

        if cam_ip:
            cam_prefix = ".".join(cam_ip.split(".")[:3]) + "."
        else:
            cam_prefix = "172.23.190."

        # Enumerate local IPs and select the one in same subnet
        hostnames = [socket.gethostname()]
        ips = set()
        for hn in hostnames:
            try:
                for info in socket.getaddrinfo(hn, None):
                    ip = info[4][0]
                    if "." in ip:
                        ips.add(ip)
            except Exception:
                pass

        # Also try a common trick: connect UDP socket to camera IP to get chosen interface IP
        if cam_ip:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect((cam_ip, 9))
                ip = s.getsockname()[0]
                s.close()
                ips.add(ip)
            except Exception:
                pass

        # Prefer same subnet
        for ip in sorted(ips):
            if ip.startswith(cam_prefix):
                return ip

        # Fallback: common GoPro host-side IP
        return "172.23.190.52"

    # ---------------- Photo batch ----------------

    async def take_photos(self, *, job_id: str, delete_from_camera: bool = True) -> BatchResult:
        async def _one(cam_id: str, cam: TunnelGoProCamera):
            # Force photo preset and let it settle (Hero13 can throw 500 if we shoot too fast)
            await cam.set_photo_mode()
            await cam.wait_until_ready(timeout_s=30.0, poll_s=0.5)
            await asyncio.sleep(0.4)  # settle after preset load

            baseline = ""
            try:
                baseline = (await cam.get_last_captured()).camera_file
            except Exception:
                baseline = ""

            # Photo on many GoPros is "start" only, but start->short delay->stop is reliable.
            # IMPORTANT: use safe_shutter_start to avoid HTTP 500 when preview/encoding/busy states collide.
            await cam.safe_shutter_start(pause_preview=True, preview_pause_s=0.4)
            await asyncio.sleep(0.15)
            await cam.shutter_stop_raw()

            await cam.wait_until_ready(timeout_s=30.0, poll_s=0.5)

            media = await cam.wait_for_last_captured(
                timeout_s=45.0,
                poll_s=0.5,
                previous=baseline or None,
            )

            filename = Path(media.camera_file).name
            out_path = self.storage.make_path(job_id=job_id, camera_id=cam_id, kind="photo", filename=filename)

            await cam.download(media=media, local_file=out_path)
            if delete_from_camera:
                await cam.delete(media=media)

            return OkItem(camera_id=cam_id, local_path=str(out_path), camera_file=media.camera_file)

        results = await self._run_all(_one)

        ok: List[OkItem] = []
        failed: List[FailItem] = []

        for cam_id, res in zip(self._cams.keys(), results):
            if isinstance(res, Exception):
                failed.append(FailItem(camera_id=cam_id, error=str(res)))
            else:
                ok.append(res)

        return BatchResult(ok=ok, failed=failed)

    # ---------------- Timed video batch (still available) ----------------

    async def record_videos(
        self,
        *,
        job_id: str,
        duration_s: float,
        delete_from_camera: bool = True,
    ) -> BatchResult:
        async def _one(cam_id: str, cam: TunnelGoProCamera):
            await cam.set_video_mode()
            await cam.wait_until_ready(timeout_s=30.0, poll_s=0.5)
            await asyncio.sleep(0.4)  # settle after preset load

            baseline = ""
            try:
                baseline = (await cam.get_last_captured()).camera_file
            except Exception:
                baseline = ""

            await cam.safe_shutter_start(pause_preview=True, preview_pause_s=0.4)
            await asyncio.sleep(max(0.2, duration_s))
            await cam.shutter_stop_raw()

            await cam.wait_until_ready(timeout_s=60.0, poll_s=0.5)
            await cam.wait_after_shutter(min_delay_s=1.2)

            media = await cam.wait_for_last_captured(timeout_s=120.0, poll_s=0.5, previous=baseline or None)

            filename = Path(media.camera_file).name
            out_path = self.storage.make_path(job_id=job_id, camera_id=cam_id, kind="video", filename=filename)

            await cam.download(media=media, local_file=out_path)
            if delete_from_camera:
                await cam.delete(media=media)

            return OkItem(camera_id=cam_id, local_path=str(out_path), camera_file=media.camera_file)

        results = await self._run_all(_one)

        ok: List[OkItem] = []
        failed: List[FailItem] = []

        for cam_id, res in zip(self._cams.keys(), results):
            if isinstance(res, Exception):
                failed.append(FailItem(camera_id=cam_id, error=str(res)))
            else:
                ok.append(res)

        return BatchResult(ok=ok, failed=failed)

    # ---------------- Manual video: START/STOP ----------------

    async def start_recording(self, *, job_id: str) -> Dict[str, str]:
        """
        Manual start: starts recording on all cameras and stores per-camera baselines.
        Returns {camera_id: baseline}.
        """
        self._recording_job = job_id
        self._recording_baseline = {}

        async def _one(cam_id: str, cam: TunnelGoProCamera):
            baseline = await cam.start_recording()
            return cam_id, baseline

        results = await self._run_all(_one)

        baselines: Dict[str, str] = {}
        for cam_id, res in zip(self._cams.keys(), results):
            if isinstance(res, Exception):
                baselines[cam_id] = ""
            else:
                cid, baseline = res
                baselines[cid] = baseline

        self._recording_baseline = baselines
        return baselines

    async def stop_recording(self, *, delete_from_camera: bool = True) -> BatchResult:
        """
        Manual stop: stops recording on all cameras, offloads the new MP4 files, deletes from camera (optional).
        Uses the baselines recorded in start_recording().
        """
        if not self._recording_job:
            raise RuntimeError("No active recording. Call start_recording(job_id=...) first.")

        job_id = self._recording_job
        baselines = dict(self._recording_baseline)

        async def _one(cam_id: str, cam: TunnelGoProCamera):
            baseline = baselines.get(cam_id, "")
            media = await cam.stop_recording_and_get_media(baseline=baseline)

            filename = Path(media.camera_file).name
            out_path = self.storage.make_path(job_id=job_id, camera_id=cam_id, kind="video", filename=filename)

            await cam.download(media=media, local_file=out_path)
            if delete_from_camera:
                await cam.delete(media=media)

            return OkItem(camera_id=cam_id, local_path=str(out_path), camera_file=media.camera_file)

        results = await self._run_all(_one)

        # clear session state
        self._recording_job = None
        self._recording_baseline = {}

        ok: List[OkItem] = []
        failed: List[FailItem] = []

        for cam_id, res in zip(self._cams.keys(), results):
            if isinstance(res, Exception):
                failed.append(FailItem(camera_id=cam_id, error=str(res)))
            else:
                ok.append(res)

        return BatchResult(ok=ok, failed=failed)
