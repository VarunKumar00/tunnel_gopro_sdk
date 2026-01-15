# examples/list_presets.py
from __future__ import annotations

import asyncio
import json

from open_gopro import WiredGoPro


async def main() -> None:
    gopro = WiredGoPro(serial="9390")  # your HERO13 ends with 9390
    await gopro.open(timeout=15, retries=3)

    # Get presets (returns JSON describing groups + presets)
    resp = await gopro.http_command.get_preset_status(include_hidden=False)
    data = resp.data  # JSON dict
    print(json.dumps(data, indent=2))

    await gopro.close()


if __name__ == "__main__":
    asyncio.run(main())
