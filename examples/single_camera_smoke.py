from __future__ import annotations

import asyncio
from pathlib import Path

from tunnel_sdk.manager import MultiCameraManager, CameraSpec
from tunnel_sdk.storage import StoragePolicy


async def main():
    storage = StoragePolicy(base_dir=Path("captures").resolve())

    cameras = [
        CameraSpec(camera_id="lane1_camA", serial_hint="390", name="hero13-A"),
    ]

    mgr = MultiCameraManager(cameras=cameras, storage=storage)

    print("[1] Connecting...")
    await mgr.connect_all()
    print(f"[OK] Connected: {mgr.cameras['lane1_camA'].ip_address}")

    print("[2] PHOTO batch...")
    res_photo = await mgr.take_photos(job_id="veh_001", delete_from_camera=True)
    print(f"[OK] Photos ok={len(res_photo.ok)} failed={len(res_photo.failed)}")
    for r in res_photo.ok:
        print(f"  - {r.camera_id}: {r.local_path} ({r.camera_file})")
    for r in res_photo.failed:
        print(f"  - {r.camera_id} FAIL: {r.error}")

    print("[3] Manual VIDEO (start -> wait 3s -> stop+offload)...")
    await mgr.start_recording(job_id="veh_001")
    await asyncio.sleep(3.0)
    res_vid = await mgr.stop_recording(delete_from_camera=True)
    print(f"[OK] Videos ok={len(res_vid.ok)} failed={len(res_vid.failed)}")
    for r in res_vid.ok:
        print(f"  - {r.camera_id}: {r.local_path} ({r.camera_file})")
    for r in res_vid.failed:
        print(f"  - {r.camera_id} FAIL: {r.error}")

    print("[4] Disconnecting...")
    await mgr.disconnect_all()
    print("[DONE]")


if __name__ == "__main__":
    asyncio.run(main())
