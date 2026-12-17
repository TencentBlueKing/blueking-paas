"""Talking to the control plane from this Runtime.

One conversation-scoped base URL and one Bearer token. Everything that crosses that
boundary -- state ingest, attachment reads, and later addon or other internal APIs --
lives here so callers do not reach for the replication package just to borrow an HTTP
client.
"""

from app_spark_agent.control_plane.client import (
    AttachmentMeta,
    AttachmentSource,
    AttachmentTooLargeError,
    ControlPlaneClient,
    ControlPlaneError,
)

__all__ = [
    "AttachmentMeta",
    "AttachmentSource",
    "AttachmentTooLargeError",
    "ControlPlaneClient",
    "ControlPlaneError",
]
