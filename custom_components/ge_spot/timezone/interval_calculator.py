"""Interval calculation utilities."""

import logging
from datetime import datetime, timedelta

from homeassistant.util import dt as dt_util

from ..const.time import (
    TimezoneReference,
    TimeInterval,
)
from ..const.network import Network

_LOGGER = logging.getLogger(__name__)


class IntervalCalculator:
    """Calculator for time interval operations."""

    def __init__(
        self,
        timezone=None,
        system_timezone=None,
        area_timezone=None,
        timezone_reference=None,
    ):
        """Initialize with optional timezone."""
        self.timezone = timezone or dt_util.DEFAULT_TIME_ZONE
        # Always use system timezone for display purposes
        self.system_timezone = system_timezone or self.timezone
        # Use area-specific timezone if provided
        self.area_timezone = area_timezone
        # Store timezone reference mode
        self.timezone_reference = timezone_reference

    def _round_to_interval(self, dt: datetime) -> datetime:
        """Round datetime to nearest interval boundary.

        Uses configured interval duration from TimeInterval.DEFAULT.
        Works for any interval duration (15-min, hourly, etc.).
        """
        interval_minutes = TimeInterval.get_interval_minutes()
        minute = (dt.minute // interval_minutes) * interval_minutes
        return dt.replace(minute=minute, second=0, microsecond=0)

    def _differs_from_area_time(self, local_time: datetime) -> bool:
        """Check if the area's clock shows another time than the given one."""
        return (
            self.area_timezone is not None
            and local_time.astimezone(self.area_timezone).utcoffset()
            != local_time.utcoffset()
        )

    def get_key(self, local_time: datetime) -> str:
        """Get the key that the price of an interval is stored and looked up with.

        Args:
            local_time: Start of the interval in the timezone of the keys

        Returns:
            Key in format HH:MM. When the clocks go back, one hour comes twice: the
            keys of its first pass end in "_1" and those of the second in "_2". With
            Home Assistant Time they do not if the area's clock shows another time
            in the first pass.
        """
        key = f"{local_time.hour:02d}:{local_time.minute:02d}"
        first, second = (local_time.replace(fold=fold) for fold in (0, 1))
        comes_twice = first.utcoffset() != second.utcoffset()
        if comes_twice and not self._differs_from_area_time(first):
            key += f"_{local_time.fold + 1}"
        return key

    def get_current_interval_key(self) -> str:
        """Get the key of the current interval, see get_key."""
        # Get current time in the specified timezone
        now = dt_util.now(self.timezone)

        _LOGGER.debug(
            f"IntervalCalculator input: timezone={self.timezone}, system_timezone={self.system_timezone}, area_timezone={self.area_timezone}, timezone_reference={self.timezone_reference}"
        )

        # If using Home Assistant Time mode, we need to compensate for timezone differences
        if self.timezone_reference == TimezoneReference.HOME_ASSISTANT:
            if self._differs_from_area_time(now):
                # Get the current time in both timezones to calculate the correct offset
                now_system = datetime.now(self.system_timezone)
                now_area = datetime.now(self.area_timezone)

                # Log the actual times for debugging
                _LOGGER.debug(
                    f"System time: {now_system.isoformat()}, Area time: {now_area.isoformat()}"
                )

                # Calculate total seconds difference to handle DST and other edge cases
                time_diff_seconds = (
                    now_area.replace(tzinfo=None) - now_system.replace(tzinfo=None)
                ).total_seconds()
                hour_diff = round(
                    time_diff_seconds / Network.Defaults.SECONDS_PER_HOUR
                )  # Convert to hours and round to nearest hour

                _LOGGER.debug(
                    f"IntervalCalculator compensation: now_system={now_system}, now_area={now_area}, hour_diff={hour_diff}"
                )

                # Round to interval and apply the offset
                rounded = self._round_to_interval(now)
                adjusted_hour = (rounded.hour - hour_diff) % 24
                interval_key = f"{adjusted_hour:02d}:{rounded.minute:02d}"
                _LOGGER.debug(
                    f"Applied timezone compensation of {-hour_diff} hours: {rounded.hour}:{rounded.minute:02d} → {interval_key}"
                )
                return interval_key

        return self.get_interval_key_for_datetime(now)

    def get_next_interval_key(self) -> str:
        """Get the key of the next interval, see get_key."""
        # In UTC, because the local time skips or repeats an hour when the clocks change
        return self.get_interval_key_for_datetime(
            dt_util.utcnow() + timedelta(minutes=TimeInterval.get_interval_minutes())
        )

    def get_interval_key_for_datetime(self, dt: datetime) -> str:
        """Get the interval key for a specific datetime.

        Args:
            dt: Datetime to get interval key for

        Returns:
            Interval key, see get_key
        """
        # Convert to target timezone
        target_dt = dt

        _LOGGER.debug(
            f"IntervalCalculator input: dt={dt}, timezone_reference={self.timezone_reference}, area_timezone={self.area_timezone}, system_timezone={self.system_timezone}"
        )

        # If using Local Area Time mode and area timezone is available
        if (
            self.timezone_reference == TimezoneReference.LOCAL_AREA
            and self.area_timezone
        ):
            target_dt = dt.astimezone(self.area_timezone)
            _LOGGER.debug(
                f"IntervalCalculator using area_timezone: target_dt={target_dt}, area_timezone={self.area_timezone}"
            )
        # Otherwise use Home Assistant Time mode
        else:
            target_dt = dt.astimezone(self.system_timezone)
            _LOGGER.debug(
                f"IntervalCalculator using system_timezone: target_dt={target_dt}, system_timezone={self.system_timezone}"
            )

        # Round to interval boundary
        rounded = self._round_to_interval(target_dt)

        # Generate the interval key
        interval_key = self.get_key(rounded)
        _LOGGER.debug(
            f"IntervalCalculator result: interval_key={interval_key}, rounded={rounded}"
        )

        return interval_key
