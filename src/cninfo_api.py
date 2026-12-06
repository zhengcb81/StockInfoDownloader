"""Compatibility imports for the published SID client and DTOs."""

from .stockinfo_dl.adapters.cninfo_api import (
    ANNOUNCEMENT_API_ENDPOINT,
    TRANSPORT_HOSTS,
    AnnounceMentApiEndpoint,
    CninfoAnnouncementClient,
)
from .stockinfo_dl.domain.cninfo_records import CninfoAnnouncement, CninfoApiError
__all__ = [
    "ANNOUNCEMENT_API_ENDPOINT",
    "AnnounceMentApiEndpoint",
    "CninfoAnnouncement",
    "CninfoAnnouncementClient",
    "CninfoApiError",
    "TRANSPORT_HOSTS",
]

