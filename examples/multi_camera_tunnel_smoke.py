# examples/multi_camera_tunnel_smoke.py
from __future__ import annotations

import asyncio
from pathlib import Path

from tunnel_sdk.manager import MultiCameraManager, CameraSpec
from tunnel_sdk.storage import StoragePolicy


async def main() -> None:
    storage = StoragePolicy(base_dir=Path("captures"))

    mgr = MultiCameraManager(
        cameras=[
            CameraSpec(camera_id="lane1_camA", serial_hint="9390", name="hero13-A"),
            # Add more later:
            # CameraSpec(camera_id="lane1_camB", serial_hint="1234", name="hero13-B"),
            # CameraSpec(camera_id="lane2_camA", serial_hint="5678", name="hero13-C"),
        ],
        storage=storage,
        concurrency=2,   # tune later based on hub stability
    )

    print("[1] Connecting all cameras...")
    await mgr.connect_all()
    print("[OK] Connected.")

    job_id = "veh_002"

    print("[2] Taking photos (batch)...")
    photos = await mgr.take_photos(job_id=job_id)
    print(f"[OK] Photos ok={len(photos.ok)} failed={len(photos.failed)}")
    for r in photos.ok:
        print(f"  - {r.camera_id}: {r.local_path}")
    for f in photos.failed:
        print(f"  - FAIL {f.camera_id}: {f.error}")

    print("[3] Recording videos (batch, 3s)...")
    vids = await mgr.record_videos(job_id=job_id, duration_s=3.0)
    print(f"[OK] Videos ok={len(vids.ok)} failed={len(vids.failed)}")
    for r in vids.ok:
        print(f"  - {r.camera_id}: {r.local_path}")
    for f in vids.failed:
        print(f"  - FAIL {f.camera_id}: {f.error}")

    print("[4] Disconnecting...")
    await mgr.disconnect_all()
    print("[DONE]")


if __name__ == "__main__":
    asyncio.run(main())
