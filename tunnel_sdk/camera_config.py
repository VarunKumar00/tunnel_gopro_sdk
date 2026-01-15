# tunnel_sdk/camera_config.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class CameraConfig:
    """
    Static configuration for a single camera.

    camera_id: logical ID used in storage paths and logs (e.g. lane1_camA)
    name: human-readable name (used in logs)
    serial_hint: last 3+ digits of GoPro serial (recommended by OpenGoPro)
    """
    camera_id: str
    name: str
    serial_hint: Optional[str] = None

