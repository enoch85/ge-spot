"""Base sensor for electricity prices."""

import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
)
from homeassistant.util import dt as dt_util, slugify

from ..const.attributes import Attributes
from ..const.config import Config
from ..const.currencies import CurrencyInfo
from ..const.defaults import Defaults
from ..const.display import DisplayUnit
from ..coordinator.data_processor import parse_interval_key

_LOGGER = logging.getLogger(__name__)


class BaseElectricityPriceSensor(SensorEntity):
    """Base sensor for electricity prices."""

    _attr_should_poll = False
    _attr_state_class = (
        None  # Prices are instantaneous, not totals. History still recorded.
    )
    _attr_device_class = SensorDeviceClass.MONETARY

    # True for sensors of the market price, before VAT, taxes and tariffs
    _use_raw = False

    # Exclude large interval price arrays from database to prevent bloat
    # These are operational data for automations, not historical data
    # The main sensor value (current_price) provides historical tracking
    _unrecorded_attributes = frozenset(
        {
            "today_interval_prices",
            "tomorrow_interval_prices",
        }
    )

    def __init__(self, coordinator, config_data, sensor_type, name_suffix):
        """Initialize the base sensor."""
        self.coordinator = coordinator
        if not isinstance(config_data, dict):
            raise TypeError("config_data must be a dictionary")

        # Store timezone service for EV Smart Charging attribute conversion.
        # The coordinator (a DataUpdateCoordinator) does not hold the timezone
        # service directly — it lives on its price_manager — so resolve from
        # either. Without this the service is always None and interval-time
        # attributes fall back to Home Assistant's default zone instead of the
        # configured area timezone.
        self._tz_service = getattr(coordinator, "_tz_service", None) or getattr(
            getattr(coordinator, "price_manager", None), "_tz_service", None
        )

        self._area = config_data.get(Attributes.AREA)
        self._vat = config_data.get(Attributes.VAT, 0)
        self._precision = config_data.get("precision", 3)
        self._sensor_type = sensor_type

        # Display settings
        self._display_unit = config_data.get(
            Config.DISPLAY_UNIT, Defaults.DISPLAY_UNIT
        )  # Get from config_data
        # Determine if subunit should be used based on the display_unit setting
        self._use_subunit = (
            self._display_unit == DisplayUnit.CENTS
        )  # Correctly determine based on _display_unit
        self._currency = config_data.get(
            Attributes.CURRENCY, CurrencyInfo.REGION_TO_CURRENCY.get(self._area)
        )

        # Create entity ID and name
        if self._area:
            area_lower = self._area.lower()
            # HA entity IDs only allow [a-z0-9_]; slugify handles areas like
            # "DE-LU" → "de_lu". Keep area_lower for unique_id so existing
            # registry entries (which permit any character) are not orphaned.
            area_slug = slugify(self._area)
            self.entity_id = f"sensor.gespot_{sensor_type.lower()}_{area_slug}"
            self._attr_name = f"GE-Spot {name_suffix} {self._area}"
            self._attr_unique_id = f"gespot_{sensor_type}_{area_lower}"
        else:
            # Log an error and potentially set default/invalid values or raise to prevent setup
            _LOGGER.error(
                "Area is not configured or is None. Cannot create sensor entity."
            )
            # Option 1: Set dummy values (might hide the config issue)
            # self.entity_id = f"sensor.gespot_{sensor_type.lower()}_invalid_area"
            # self._attr_name = f"GE-Spot {name_suffix} (Invalid Area)"
            # self._attr_unique_id = f"gespot_{sensor_type}_invalid_area"
            # Option 2: Raise an error to clearly signal failed setup (might be better)
            raise ValueError("Area configuration is missing, cannot initialize sensor.")

        # Set unit based on display_unit configuration
        if self._use_subunit:
            subunit = CurrencyInfo.SUBUNIT_NAMES.get(self._currency, "cents")
            self._attr_native_unit_of_measurement = f"{subunit}/kWh"
        else:
            self._attr_native_unit_of_measurement = f"{self._currency}/kWh"

        self._attr_suggested_display_precision = self._precision

    @property
    def _target_timezone(self):
        """Timezone used for interval-time attributes.

        Interval keys are in the configured area timezone (Local Area Time
        mode), so datetimes and current-hour lookups must use the same zone.
        Falls back to Home Assistant's default zone only if the service is
        unavailable.
        """
        if self._tz_service:
            return self._tz_service.target_timezone
        return dt_util.get_default_time_zone()

    @property
    def available(self):
        """Return if entity is available."""
        return (
            self.coordinator.last_update_success and self.coordinator.data is not None
        )

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        if not self.coordinator.data:
            return {}

        # Initialize attributes dictionary
        attrs = {
            "currency": self._currency,
            "area": self._area,
            "vat": f"{self._vat * 100:.1f}%",
            "display_unit": self._display_unit,
            "use_subunit": self._use_subunit,
            # Access source directly from IntervalPriceData
            "data_source": (
                self.coordinator.data.source if self.coordinator.data else "unknown"
            ),
        }

        # Add timestamps if available
        if self.coordinator.data and hasattr(
            self.coordinator.data, "_last_fetch_attempt"
        ):
            attrs["last_api_fetch"] = self.coordinator.data._last_fetch_attempt

        # Add simplified source info
        source_info = {}

        # Show validated sources (what's been tested and working)
        if self.coordinator.data and hasattr(self.coordinator, "price_manager"):
            # Get live validated sources from coordinator's price manager (not cached snapshot)
            validated_sources = self.coordinator.price_manager.get_validated_sources()
            if validated_sources:
                source_info["validated_sources"] = validated_sources

        # Show failed sources with details
        if self.coordinator.data and hasattr(self.coordinator, "price_manager"):
            # Get live failed source details from coordinator's price manager
            failed_source_details = (
                self.coordinator.price_manager.get_failed_source_details()
            )
            if failed_source_details:
                source_info["failed_sources"] = failed_source_details

        # Show active source (what's currently used) - but not if it's redundant with Data source
        # Only show active_source in source_info if we have other info to display
        # (Otherwise users see it twice: once as "Data source" and once as "active_source")

        # Only add source_info if it contains data
        if source_info:
            # Add active source to source_info only if we have other diagnostic info
            if self.coordinator.data and self.coordinator.data.source not in (
                "unknown",
                "None",
            ):
                source_info["active_source"] = self.coordinator.data.source
            attrs["source_info"] = source_info

        # Add timezone info
        if self.coordinator.data and self.coordinator.data.target_timezone:
            attrs["ha_timezone"] = self.coordinator.data.target_timezone

        if self.coordinator.data and self.coordinator.data.source_timezone:
            attrs["api_timezone"] = self.coordinator.data.source_timezone

        # Add data validity information (computed property)
        if self.coordinator.data:
            validity = self.coordinator.data.data_validity
            if validity:
                # Add data validity info for monitoring
                data_validity_info = {}

                if validity.data_valid_until:
                    data_validity_info["data_valid_until"] = (
                        validity.data_valid_until.isoformat()
                        if hasattr(validity.data_valid_until, "isoformat")
                        else str(validity.data_valid_until)
                    )

                if validity.last_valid_interval:
                    data_validity_info["last_valid_interval"] = (
                        validity.last_valid_interval
                    )

                data_validity_info["interval_count"] = validity.interval_count
                data_validity_info["today_intervals"] = validity.today_interval_count
                data_validity_info["tomorrow_intervals"] = (
                    validity.tomorrow_interval_count
                )
                data_validity_info["has_current_interval"] = (
                    validity.has_current_interval
                )

                # Calculate intervals remaining
                try:
                    now = dt_util.now()
                    intervals_remaining = validity.intervals_remaining(now)
                    data_validity_info["intervals_remaining"] = intervals_remaining
                except Exception as e:
                    _LOGGER.warning(f"Failed to calculate intervals_remaining: {e}")

                attrs["data_validity"] = data_validity_info

        # Add error information if present (for diagnostics)
        if self.coordinator.data and hasattr(self.coordinator.data, "_error"):
            error_msg = self.coordinator.data._error
            if error_msg:
                error_info = {"message": error_msg}
                if (
                    hasattr(self.coordinator.data, "_error_code")
                    and self.coordinator.data._error_code
                ):
                    error_info["code"] = self.coordinator.data._error_code
                attrs["error"] = error_info

        # Interval prices of both days, for automations and charts
        data = self.coordinator.data
        today = dt_util.now().astimezone(self._target_timezone).date()
        days = {
            "today_interval_prices": (
                data.today_interval_prices,
                data.today_raw_prices,
                today,
            ),
            "tomorrow_interval_prices": (
                data.tomorrow_interval_prices,
                data.tomorrow_raw_prices,
                today + timedelta(days=1),
            ),
        }
        for name, (prices, raw_prices, day) in days.items():
            # A market price sensor lists the market price itself (Issue #131)
            if self._use_raw:
                prices, raw_prices = raw_prices, {}
            attrs[name] = self._price_list(prices, day, raw_prices)

        return attrs

    def _price_list(
        self,
        prices: Dict[str, float],
        day: date,
        raw_prices: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """Convert a day's prices to the list format EV Smart Charging expects.

        Args:
            prices: Prices by interval key ("HH:MM", with "_1" and "_2" for the hour
                that repeats when the clocks go back)
            day: Date of the prices
            raw_prices: Market prices (Issue #40), added as "raw_value"

        Returns:
            Entries with "time" (datetime object, not a string) and "value"
        """
        price_list = []
        # The second pass of a repeated hour comes after the whole first one
        for key in sorted(prices, key=lambda key: (key[:2], key.endswith("_2"), key)):
            try:
                start = time(*parse_interval_key(key), fold=int(key.endswith("_2")))
                entry = {
                    "time": datetime.combine(day, start, self._target_timezone),
                    "value": round(float(prices[key]), 4),
                }
                raw_price = raw_prices.get(key) if raw_prices else None
                if raw_price is not None:
                    entry["raw_value"] = round(float(raw_price), 4)
            except (TypeError, ValueError) as e:
                _LOGGER.debug("Skipping interval %s: %s", key, e)
                continue
            price_list.append(entry)
        return price_list

    async def async_added_to_hass(self):
        """When entity is added to hass."""
        self.async_on_remove(
            self.coordinator.async_add_listener(self.async_write_ha_state)
        )

    async def async_update(self):
        """Update the entity."""
        await self.coordinator.async_request_refresh()
