# examples/preview_grid.py
from __future__ import annotations

import asyncio
import math
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

import cv2
import numpy as np

from tunnel_sdk.manager import MultiCameraManager, CameraSpec
from tunnel_sdk.storage import StoragePolicy


# --------- FFmpeg UDP rawvideo reader ---------

@dataclass
class FFmpegReader:
    cam_id: str
    proc: subprocess.Popen
    w: int
    h: int

    def read_frame(self) -> Optional[np.ndarray]:
        n = self.w * self.h * 3
        assert self.proc.stdout is not None
        buf = self.proc.stdout.read(n)
        if not buf or len(buf) != n:
            return None
        frame = np.frombuffer(buf, np.uint8).reshape((self.h, self.w, 3))
        return frame

    def stop(self) -> None:
        try:
            self.proc.kill()
        except Exception:
            pass


def start_ffmpeg_udp_reader(cam_id: str, *, port: int, w: int, h: int) -> FFmpegReader:
    """
    Reads GoPro UDP preview stream (MPEG-TS / HEVC) and outputs raw BGR frames to stdout.
    Uses low-latency flags to reduce lag.
    """
    ffmpeg = os.environ.get("FFMPEG_PATH", "ffmpeg")
    url = f"udp://0.0.0.0:{port}?fifo_size=5000000&overrun_nonfatal=1"

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        # low-latency knobs
        "-fflags", "nobuffer",
        "-flags", "low_delay",
        "-analyzeduration", "0",
        "-probesize", "32k",
        "-i", url,
        # video only
        "-an",
        # scale in ffmpeg to reduce CPU in OpenCV
        "-vf", f"scale={w}:{h}",
        "-pix_fmt", "bgr24",
        "-f", "rawvideo",
        "pipe:1",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=10**8,
    )
    return FFmpegReader(cam_id=cam_id, proc=proc, w=w, h=h)


# --------- Grid render helpers ---------

def make_grid(frames: Dict[str, np.ndarray], order: list[str], tile_w: int, tile_h: int) -> np.ndarray:
    n = len(order)
    cols = int(math.ceil(math.sqrt(n)))
    rows = int(math.ceil(n / cols))

    grid = np.zeros((rows * tile_h, cols * tile_w, 3), dtype=np.uint8)

    for idx, cam_id in enumerate(order):
        r = idx // cols
        c = idx % cols
        tile = frames.get(cam_id)

        if tile is None:
            tile = np.zeros((tile_h, tile_w, 3), dtype=np.uint8)

        if tile.shape[0] != tile_h or tile.shape[1] != tile_w:
            tile = cv2.resize(tile, (tile_w, tile_h))

        y0, y1 = r * tile_h, (r + 1) * tile_h
        x0, x1 = c * tile_w, (c + 1) * tile_w
        grid[y0:y1, x0:x1] = tile

        cv2.putText(
            grid,
            cam_id,
            (x0 + 10, y0 + 25),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )

    return grid


async def main():
    captures_dir = Path("captures").resolve()
    print(f"[CAPTURES] {captures_dir}")
    storage = StoragePolicy(base_dir=captures_dir)

    # --- Cameras you have (add more later) ---
    cameras = [
        CameraSpec(camera_id="lane1_camA", name="hero13-A", serial_hint="390"),
        # CameraSpec(camera_id="lane1_camB", name="hero13-B", serial_hint="123"),
    ]

    # UDP preview ports per camera (unique per camera)
    preview_ports: Dict[str, int] = {
        "lane1_camA": 8554,
        # "lane1_camB": 8555,
    }

    mgr = MultiCameraManager(cameras=cameras, storage=storage)

    print("[1] Connecting cameras...")
    await mgr.connect_all()
    print("[OK] Connected.")

    pc_host_ip = mgr.get_pc_ip_for_camera_link()
    print(f"[OK] PC host IP: {pc_host_ip}")

    print("[2] Enabling preview streams...")
    for cam_id, cam in mgr.cameras.items():
        port = preview_ports.get(cam_id, 8554)
        await cam.preview_start(host=pc_host_ip, port=port)
    print("[OK] Preview enabled.")

    # Start ffmpeg readers
    tile_w, tile_h = 640, 360
    readers: Dict[str, FFmpegReader] = {}
    for cam_id in mgr.cameras.keys():
        port = preview_ports.get(cam_id, 8554)
        readers[cam_id] = start_ffmpeg_udp_reader(cam_id, port=port, w=tile_w, h=tile_h)

    ordered = list(mgr.cameras.keys())

    cv2.namedWindow("Tunnel Preview", cv2.WINDOW_NORMAL)
    cv2.resizeWindow("Tunnel Preview", max(tile_w, tile_w * len(ordered)), tile_h)

    print("[3] Live preview started.")
    print("Controls: [P]=photo  [R]=REC start  [S]=REC stop+offload  [Q]=quit")

    recording_active = False

    try:
        while True:
            frames: Dict[str, np.ndarray] = {}
            for cam_id, rdr in readers.items():
                frame = rdr.read_frame()
                if frame is not None:
                    frames[cam_id] = frame

            grid = make_grid(frames, ordered, tile_w=tile_w, tile_h=tile_h)
            cv2.imshow("Tunnel Preview", grid)

            key = cv2.waitKey(1) & 0xFF

            if key in (ord("q"), ord("Q")):
                break

            # PHOTO batch
            if key in (ord("p"), ord("P")):
                print("[CMD] PHOTO")
                res = await mgr.take_photos(job_id="veh_live", delete_from_camera=True)

                print(f"[OK] Photos ok={len(res.ok)} failed={len(res.failed)}")
                for item in res.ok:
                    print(f"  - {item.camera_id}: {item.local_path} ({item.camera_file})")
                for item in res.failed:
                    print(f"  - {item.camera_id} FAIL: {item.error}")

            # REC START batch
            if key in (ord("r"), ord("R")):
                if recording_active:
                    print("[WARN] Recording already active. Press S to stop.")
                else:
                    print("[CMD] START RECORDING")
                    await mgr.start_recording(job_id="veh_live")
                    recording_active = True
                    print("[OK] Recording started.")

            # REC STOP + OFFLOAD batch
            if key in (ord("s"), ord("S")):
                if not recording_active:
                    print("[WARN] No active recording. Press R first.")
                else:
                    print("[CMD] STOP RECORDING + OFFLOAD")
                    res = await mgr.stop_recording(delete_from_camera=True)
                    recording_active = False

                    print(f"[OK] Videos ok={len(res.ok)} failed={len(res.failed)}")
                    for item in res.ok:
                        print(f"  - {item.camera_id}: {item.local_path} ({item.camera_file})")
                    for item in res.failed:
                        print(f"  - {item.camera_id} FAIL: {item.error}")

            await asyncio.sleep(0)

    finally:
        print("[4] Shutting down...")
        try:
            for cam in mgr.cameras.values():
                try:
                    await cam.preview_stop()
                except Exception:
                    pass
        except Exception:
            pass

        for rdr in readers.values():
            rdr.stop()

        cv2.destroyAllWindows()
        await mgr.disconnect_all()
        print("[DONE]")


if __name__ == "__main__":
    asyncio.run(main())
