from __future__ import annotations

import asyncio
import json
import httpx

from open_gopro import WiredGoPro


async def get_json(client: httpx.AsyncClient, base: str, path: str, params: dict | None = None) -> dict:
    r = await client.get(f"{base}{path}", params=params)
    print("GET", path, "->", r.status_code)
    r.raise_for_status()
    return r.json() if r.content else {}


async def main() -> None:
    gopro = WiredGoPro(serial="9390")
    await gopro.open(timeout=15, retries=3)
    await gopro.http_command.wired_usb_control(control=1)

    ip = gopro.ip_address
    base = f"http://{ip}:8080"

    async with httpx.AsyncClient(timeout=10) as client:
        # 1) state BEFORE
        s1 = await get_json(client, base, "/gopro/camera/state")
        print("\n=== STATE BEFORE ===")
        print(json.dumps(s1, indent=2)[:4000])

        # 2) load preset (photo single = 65536)
        await get_json(client, base, "/gopro/camera/presets/load", {"id": 65536})

        # 3) poll state for a few seconds AFTER preset load
        print("\nPolling state after preset load...")
        for i in range(1, 11):
            await asyncio.sleep(0.5)
            s = await get_json(client, base, "/gopro/camera/state")
            # Print only small part to reduce spam; full dump if needed
            print(f"poll {i}: keys={list(s.keys())}")

        # 4) fire shutter/start
        await get_json(client, base, "/gopro/camera/shutter/start")

        # 5) last captured
        last = await get_json(client, base, "/gopro/media/last_captured")
        print("\n=== LAST CAPTURED ===")
        print(json.dumps(last, indent=2))

    await gopro.close()


if __name__ == "__main__":
    asyncio.run(main())
