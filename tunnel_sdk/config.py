# tunnel_sdk/config.py
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List


@dataclass(frozen=True)
class CameraConfig:
    camera_id: str
    serial_hint: str  # last 3-4 digits
    name: str
    preview_port: int


# ✅ Update this as you add cameras
CAMERAS: List[CameraConfig] = [
    CameraConfig(camera_id="lane1_camA", serial_hint="9390", name="hero13-A", preview_port=8554),
    # CameraConfig(camera_id="lane1_camB", serial_hint="1234", name="hero13-B", preview_port=8555),
]

CAPTURE_BASE_DIR = Path("captures")

DEFAULT_VIDEO_DURATION_S = 3.0

# Handy map (camera_id -> preview port)
PREVIEW_PORTS: Dict[str, int] = {c.camera_id: c.preview_port for c in CAMERAS}
