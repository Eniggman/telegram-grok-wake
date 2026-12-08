"""Timezone helper. The zone is configurable with TG_TIMEZONE (IANA name); default: UTC."""

from __future__ import annotations

import os
from datetime import timezone
from zoneinfo import ZoneInfo


def tz_name(preferred: str | None = None) -> str:
    """Explicit name, else TG_TIMEZONE, else UTC."""
    return (preferred or os.environ.get("TG_TIMEZONE") or "UTC").strip() or "UTC"


def local_tz(preferred: str | None = None):
    """ZoneInfo for the configured zone; UTC if the name is unknown."""
    name = tz_name(preferred)
    try:
        return ZoneInfo(name)
    except Exception:
        return timezone.utc
