# tunnel_sdk/camera.py
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Any

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from open_gopro import WiredGoPro

from .errors import CameraNotConnectedError, CameraCommandError, MediaNotReadyError


@dataclass(frozen=True)
class MediaRef:
    camera_file: str  # e.g. "100GOPRO/GP011247.JPG"


@dataclass(frozen=True)
class DownloadResult:
    media: MediaRef
    local_file: Path


class TunnelGoProCamera:
    """
    One-camera wrapper for a fixed, stationary GoPro connected over USB (wired).

    Key design points:
      - Use OpenGoPro WiredGoPro for discovery/open/close + keep-alive
      - Use raw HTTP endpoints for a few operations where we want strict control
      - Provide "safe shutter" helpers that pause preview, wait ready, and retry on 500s
    """

    def __init__(
        self,
        *,
        name: str,
        serial_hint: Optional[str] = None,
        keepalive_interval_s: float = 2.0,
        command_retries: int = 3,
    ) -> None:
        self.name = name
        self.serial_hint = serial_hint
        self.keepalive_interval_s = keepalive_interval_s
        self.command_retries = command_retries

        self._gopro: Optional[WiredGoPro] = None
        self._keepalive_task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()

    # ----------------- basic properties -----------------

    @property
    def is_connected(self) -> bool:
        return self._gopro is not None and bool(self._gopro.is_open)

    @property
    def ip_address(self) -> str:
        if not self._gopro:
            raise CameraNotConnectedError(f"[{self.name}] not connected")
        return self._gopro.ip_address

    def _require(self) -> WiredGoPro:
        if not self._gopro:
            raise CameraNotConnectedError(f"[{self.name}] not connected")
        return self._gopro

    # ----------------- connection / keepalive -----------------

    async def connect(self, *, timeout: int = 10, retries: int = 2) -> None:
        """
        Open WiredGoPro, enable wired USB control, wait until camera is ready,
        and start keepalive.
        """
        if self._gopro is not None:
            return

        gopro = WiredGoPro(serial=self.serial_hint)
        try:
            await gopro.open(timeout=timeout, retries=retries)
            self._gopro = gopro

            # Enable wired USB control (required for USB control flows)
            await self._run(lambda: gopro.http_command.wired_usb_control(control=1))

            # Camera may be busy right after connect / SD ops; wait a bit longer
            await self.wait_until_ready(timeout_s=30.0, poll_s=0.5)

            self.start_keepalive()
        except Exception as e:
            try:
                await gopro.close()
            except Exception:
                pass
            self._gopro = None
            raise CameraCommandError(f"[{self.name}] connect failed: {e}") from e

    async def disconnect(self) -> None:
        self.stop_keepalive()
        if self._gopro is None:
            return
        try:
            await self._gopro.close()
        finally:
            self._gopro = None

    def start_keepalive(self) -> None:
        if self._keepalive_task and not self._keepalive_task.done():
            return
        self._keepalive_task = asyncio.create_task(
            self._keepalive_loop(), name=f"{self.name}-keepalive"
        )

    def stop_keepalive(self) -> None:
        if self._keepalive_task:
            self._keepalive_task.cancel()
            self._keepalive_task = None

    async def _keepalive_loop(self) -> None:
        while True:
            try:
                gopro = self._require()
                await self._run(lambda: gopro.http_command.set_keep_alive())
            except asyncio.CancelledError:
                return
            except Exception:
                pass
            await asyncio.sleep(self.keepalive_interval_s)
            
    async def start_recording(self) -> str:
        """
        Start recording and return baseline last_captured for later detection on stop.
        """
        await self.set_video_mode()
        await self.wait_until_ready(timeout_s=25.0, poll_s=0.5)

        baseline = ""
        try:
            baseline = (await self.get_last_captured()).camera_file
        except Exception:
            baseline = ""

        # Use safe start so preview doesn't conflict
        await self.safe_shutter_start(pause_preview=True, preview_pause_s=0.4)
        await self.wait_after_shutter(min_delay_s=0.2)
        return baseline

    async def stop_recording_and_get_media(self, *, baseline: str) -> MediaRef:
        """
        Stop recording and wait for the new MP4 to appear.
        """
        await self.shutter_stop_raw()
        await self.wait_until_ready(timeout_s=45.0, poll_s=0.5)
        await self.wait_after_shutter(min_delay_s=1.5)

        media = await self.wait_for_last_captured(
            timeout_s=120.0,
            poll_s=0.5,
            previous=baseline or None,
        )
        return media

    # ----------------- raw HTTP helpers -----------------

    async def _raw_get(self, path: str, params: dict | None = None, *, timeout_s: float = 10.0) -> dict:
        """
        Raw GET with better error messages (includes response body).
        """
        gopro = self._require()
        base = f"http://{gopro.ip_address}:8080"
        url = f"{base}{path}"

        async with httpx.AsyncClient(timeout=timeout_s) as client:
            r = await client.get(url, params=params)
            if r.status_code >= 400:
                body = ""
                try:
                    body = r.text
                except Exception:
                    body = "<no body>"
                raise CameraCommandError(
                    f"[{self.name}] HTTP {r.status_code} for {url} params={params} body={body}"
                )
            return r.json() if r.content else {}

    async def get_state(self) -> dict:
        return await self._raw_get("/gopro/camera/state")

    # ----------------- readiness checks -----------------

    async def wait_until_ready(self, *, timeout_s: float = 10.0, poll_s: float = 0.5) -> None:
        """
        Open GoPro docs: best practice is to wait until System Busy + Encoding Active are unset
        before sending commands other than status queries. :contentReference[oaicite:1]{index=1}

        We approximate this by checking:
          - status["8"]  (commonly used as "busy")
          - status["10"] (commonly used as "encoding active" across models/firmware)
        If firmware uses different IDs, this still works as a short settle/poll loop.
        """
        deadline = asyncio.get_event_loop().time() + timeout_s
        last = None

        while asyncio.get_event_loop().time() < deadline:
            st = await self.get_state()
            last = st
            status = st.get("status", {})

            busy = int(status.get("8", 0) or 0)
            enc  = int(status.get("10", 0) or 0)

            if busy == 0 and enc == 0:
                return

            await asyncio.sleep(poll_s)

        raise CameraCommandError(
            f"[{self.name}] camera not ready after {timeout_s}s (last_status={last.get('status') if isinstance(last, dict) else last})"
        )

    async def wait_after_shutter(self, *, min_delay_s: float = 1.0) -> None:
        """
        Small settle delay after shutter actions (helps last_captured update reliably).
        """
        await asyncio.sleep(min_delay_s)

    # ----------------- preset helpers -----------------

    async def load_preset(self, preset_id: int) -> None:
        await self._raw_get("/gopro/camera/presets/load", params={"id": preset_id})

    async def set_photo_mode(self) -> None:
        # Your camera's Photo Single preset
        await self.load_preset(65536)

    async def set_video_mode(self) -> None:
        # Your camera's Video preset
        await self.load_preset(0)

    # ----------------- preview stream helpers -----------------

    async def preview_start(self, *, host: str, port: int) -> None:
        # As used in Open GoPro tutorials: stream can be viewed at udp://@:8554 :contentReference[oaicite:2]{index=2}
        await self._raw_get("/gopro/camera/stream/start", params={"host": host, "port": port})

    async def preview_stop(self) -> None:
        # stop endpoint exists in the HTTP API; we call it defensively
        await self._raw_get("/gopro/camera/stream/stop")

    # ----------------- shutter + safe shutter -----------------

    async def shutter_start_raw(self) -> None:
        await self._raw_get("/gopro/camera/shutter/start")

    async def shutter_stop_raw(self) -> None:
        await self._raw_get("/gopro/camera/shutter/stop")

    async def safe_shutter_start(
        self,
        *,
        pause_preview: bool = True,
        preview_pause_s: float = 0.4,
        retry_recover: bool = True,
    ) -> None:
        """
        A robust shutter start:
          - wait ready (busy+encoding clear)
          - stop preview stream (optional)
          - attempt shutter start
          - on error, do recovery (stop shutter + wait + retry)
        """
        await self.wait_until_ready(timeout_s=20.0, poll_s=0.5)

        if pause_preview:
            try:
                await self.preview_stop()
                await asyncio.sleep(preview_pause_s)
            except Exception:
                pass  # preview might not be running; ignore

        try:
            await self.shutter_start_raw()
            return
        except Exception as e:
            if not retry_recover:
                raise

            # Recovery sequence
            try:
                await self.shutter_stop_raw()
            except Exception:
                pass

            await asyncio.sleep(0.6)
            await self.wait_until_ready(timeout_s=20.0, poll_s=0.5)

            # One more attempt
            try:
                await self.shutter_start_raw()
                return
            except Exception as e2:
                # snapshot for debugging
                try:
                    st = await self.get_state()
                except Exception:
                    st = {"status": "unavailable"}
                raise CameraCommandError(
                    f"[{self.name}] safe_shutter_start failed. first_err={e} second_err={e2} state={st.get('status')}"
                ) from e2

    # ----------------- last captured / download / delete -----------------

    async def get_last_captured(self) -> MediaRef:
        gopro = self._require()
        resp = await self._run(lambda: gopro.http_command.get_last_captured_media())
        media_path = getattr(resp, "data", None)
        if not media_path:
            raise MediaNotReadyError(f"[{self.name}] last captured media not available")
        return MediaRef(camera_file=str(media_path))

    async def wait_for_last_captured(
        self,
        *,
        timeout_s: float = 10.0,
        poll_s: float = 0.5,
        previous: str | None = None,
    ) -> MediaRef:
        if previous is None:
            try:
                previous = (await self.get_last_captured()).camera_file
            except Exception:
                previous = None

        deadline = asyncio.get_event_loop().time() + timeout_s
        last_err: Optional[Exception] = None

        while asyncio.get_event_loop().time() < deadline:
            try:
                cur = await self.get_last_captured()
                if previous is None or cur.camera_file != previous:
                    return cur
            except Exception as e:
                last_err = e
            await asyncio.sleep(poll_s)

        raise MediaNotReadyError(
            f"[{self.name}] last_captured did not change within {timeout_s}s (previous={previous}). Last error: {last_err}"
        )

    async def download(self, *, media: MediaRef, local_file: Path) -> DownloadResult:
        gopro = self._require()
        local_file.parent.mkdir(parents=True, exist_ok=True)

        resp = await self._run(
            lambda: gopro.http_command.download_file(camera_file=media.camera_file, local_file=local_file)
        )
        written = getattr(resp, "data", None) or local_file

        written_p = Path(written)
        if not written_p.exists() or written_p.stat().st_size == 0:
            raise CameraCommandError(f"[{self.name}] download produced empty file: {written_p}")

        return DownloadResult(media=media, local_file=written_p)

    async def delete(self, *, media: MediaRef) -> None:
        gopro = self._require()
        await self._run(lambda: gopro.http_command.delete_file(path=media.camera_file))

    # ----------------- internal retry/serialization -----------------

    def _retry_decorator(self):
        return retry(
            reraise=True,
            stop=stop_after_attempt(self.command_retries),
            wait=wait_exponential(multiplier=0.3, min=0.3, max=2.0),
            retry=retry_if_exception_type((OSError, TimeoutError, CameraCommandError)),
        )

    async def _run(self, fn: Any):
        decorated = self._retry_decorator()(fn)
        async with self._lock:
            try:
                return await decorated()
            except Exception as e:
                raise CameraCommandError(f"[{self.name}] command failed: {e}") from e
