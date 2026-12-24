"""Timezone utility functions to avoid circular imports."""

import logging
from datetime import tzinfo, timezone
from typing import Optional

import zoneinfo

from ..const.time import TimezoneConstants, TimezoneName
from ..const.api import SourceTimezone

_LOGGER = logging.getLogger(__name__)


def get_source_timezone(source: str, area: Optional[str] = None) -> str:
    """Get timezone for a specific API source.

    Args:
        source: Source identifier
        area: Optional area code

    Returns:
        Timezone string
    """
    if source in SourceTimezone.API_TIMEZONES:
        tz = SourceTimezone.API_TIMEZONES.get(source)
        _LOGGER.debug(f"Found timezone {tz} for source {source}")
        return tz

    # If source is not a recognized Source constant, it might be a direct timezone string
    if "/" in source:  # Looks like a timezone string (e.g. "Europe/Berlin")
        return source

    # Log clear error but return fallback
    _LOGGER.error(f"No timezone definition found for source: {source}")
    return TimezoneConstants.DEFAULT_FALLBACK


def get_timezone_object(timezone_id: str) -> tzinfo:
    """Get timezone object for a timezone ID.

    Args:
        timezone_id: Timezone identifier

    Returns:
        Timezone object

    Raises:
        ValueError: If timezone_id is invalid or cannot be resolved
    """
    if isinstance(timezone_id, tzinfo):
        # If already a tzinfo object (like datetime.timezone.utc), return as is
        return timezone_id

    # Special case for UTC
    if timezone_id in ("UTC", "Z", "GMT", "GMT0", "GMT+0", "GMT-0"):
        return timezone.utc

    # Convert common timezone names to IANA names
    iana_timezone_id = TimezoneName.get_iana_name(timezone_id)

    try:
        return zoneinfo.ZoneInfo(iana_timezone_id)
    except Exception as e:
        error_msg = f"Invalid source timezone identifier: {timezone_id}"
        _LOGGER.error(
            f"Failed to get timezone object for {timezone_id} (as {iana_timezone_id}): {e}"
        )
        raise ValueError(error_msg)
