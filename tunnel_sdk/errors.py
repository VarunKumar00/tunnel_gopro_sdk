# tunnel_sdk/errors.py

class TunnelSdkError(Exception):
    """Base error for the tunnel SDK."""


class CameraNotConnectedError(TunnelSdkError):
    """Camera was used before connect/open."""


class CameraCommandError(TunnelSdkError):
    """A camera command failed."""


class MediaNotReadyError(TunnelSdkError):
    """Media not ready / not found within expected time."""
