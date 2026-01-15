# tunnel_sdk/storage.py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class StoragePolicy:
    """
    Controls how files are stored on the PC.

    Layout:
      <base>/<job_id>/<camera_id>/<kind>/YYYYMMDD_HHMMSS_<orig_filename>
    """
    base_dir: Path | str = Path("captures")

    def _base(self) -> Path:
        return self.base_dir if isinstance(self.base_dir, Path) else Path(self.base_dir)

    def ensure(self) -> None:
        self._base().mkdir(parents=True, exist_ok=True)

    def make_path(self, *, job_id: str, camera_id: str, kind: str, filename: str) -> Path:
        self.ensure()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_job = str(job_id).replace(" ", "_")
        safe_cam = str(camera_id).replace(" ", "_")
        safe_kind = str(kind).replace(" ", "_")

        out_dir = self._base() / safe_job / safe_cam / safe_kind
        out_dir.mkdir(parents=True, exist_ok=True)

        return out_dir / f"{ts}_{filename}"
