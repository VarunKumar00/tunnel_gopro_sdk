# examples/set_photo_group.py
from __future__ import annotations

import asyncio
import httpx

from open_gopro import WiredGoPro


async def main() -> None:
    gopro = WiredGoPro(serial="9390")
    await gopro.open(timeout=15, retries=3)

    ip = gopro.ip_address
    base = f"http://{ip}:8080"

    await gopro.http_command.wired_usb_control(control=1)

    async with httpx.AsyncClient(timeout=10) as client:
        # Force Photo group
        r = await client.get(f"{base}/gopro/camera/presets/set_group", params={"id": 1001})
        print("HTTP", r.status_code, r.text)
        r.raise_for_status()

    await gopro.close()


if __name__ == "__main__":
    asyncio.run(main())
