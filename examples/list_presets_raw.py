# examples/list_presets_raw.py
from __future__ import annotations

import asyncio
import json
import httpx

from open_gopro import WiredGoPro


async def main() -> None:
    gopro = WiredGoPro(serial="9390")
    await gopro.open(timeout=15, retries=3)

    ip = gopro.ip_address
    base = f"http://{ip}:8080"

    # Enable wired USB control first (same as your wrapper does)
    await gopro.http_command.wired_usb_control(control=1)

    # IMPORTANT: For HERO13, call presets/get WITHOUT include-hidden query param
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(f"{base}/gopro/camera/presets/get")
        print("HTTP", r.status_code)
        r.raise_for_status()
        data = r.json()
        print(json.dumps(data, indent=2))

    await gopro.close()


if __name__ == "__main__":
    asyncio.run(main())
