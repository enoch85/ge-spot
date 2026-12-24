"""Parser for Stromligning API responses."""

import logging
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, List

from ...const.sources import Source
from ...const.currencies import Currency
from ..base.price_parser import BasePriceParser
from ..interval_expander import convert_to_target_intervals
from ...const.energy import EnergyUnit  # Add this import

_LOGGER = logging.getLogger(__name__)


class StromligningParser(BasePriceParser):
    """Parser for Stromligning API responses."""

    def __init__(self, source: str = Source.STROMLIGNING, timezone_service=None):
        """Initialize the parser.

        Args:
            source: Source identifier (defaults to Source.STROMLIGNING)
            timezone_service: Optional timezone service
        """
        super().__init__(source, timezone_service)

    def parse(self, raw_data: Any) -> Dict[str, Any]:
        """Parse Stromligning API response.

        Args:
            raw_data: Raw API response data

        Returns:
            Parsed data with interval prices
        """
        result = {
            "interval_raw": {},
            "currency": Currency.DKK,
            "timezone": "Europe/Copenhagen",
            "source_unit": EnergyUnit.KWH,  # Stromligning provides prices in kWh
        }

        # Check for valid data
        if not raw_data:
            _LOGGER.warning("Empty Stromligning data received")
            return result

        # --- Find the list of prices ---
        prices_list = None
        if isinstance(raw_data, dict):
            # Direct 'prices' key (most common case from API adapter)
            if "prices" in raw_data and isinstance(raw_data["prices"], list):
                prices_list = raw_data["prices"]
                _LOGGER.debug("Using top-level 'prices' list.")
            # Check if raw_data itself contains the list (less likely)
            elif (
                "raw_data" in raw_data
                and isinstance(raw_data["raw_data"], dict)
                and "prices" in raw_data["raw_data"]
                and isinstance(raw_data["raw_data"]["prices"], list)
            ):
                prices_list = raw_data["raw_data"]["prices"]
                _LOGGER.debug("Using 'prices' list nested under 'raw_data'.")
            # Check if raw_data contains a JSON string to decode
            elif "raw_data" in raw_data and isinstance(raw_data["raw_data"], str):
                try:
                    json_data = json.loads(raw_data["raw_data"])
                    if "prices" in json_data and isinstance(json_data["prices"], list):
                        prices_list = json_data["prices"]
                        _LOGGER.debug(
                            "Using 'prices' list decoded from JSON string in 'raw_data'."
                        )
                except json.JSONDecodeError as e:
                    _LOGGER.warning(
                        f"Failed to parse Stromligning raw data string as JSON: {e}"
                    )
        # Check if the input is a JSON string itself
        elif isinstance(raw_data, str):
            try:
                json_data = json.loads(raw_data)
                if "prices" in json_data and isinstance(json_data["prices"], list):
                    prices_list = json_data["prices"]
                    _LOGGER.debug(
                        "Using 'prices' list decoded from direct JSON string input."
                    )
            except json.JSONDecodeError as e:
                _LOGGER.warning(
                    f"Failed to parse Stromligning direct string input as JSON: {e}"
                )

        # --- Validate extracted prices list ---
        if not prices_list:
            _LOGGER.warning(
                "No valid 'prices' list found in Stromligning data after checking various structures."
            )
            _LOGGER.debug(f"Data received by Stromligning parser: {raw_data}")
            return result

        # --- Parse the list ---
        self._parse_price_list(prices_list, result)

        return result

    def extract_metadata(self, data: Any) -> Dict[str, Any]:
        """Extract metadata from Stromligning API response.

        Args:
            data: Raw API response data

        Returns:
            Metadata dictionary
        """
        metadata = super().extract_metadata(data)
        metadata.update(
            {
                "currency": Currency.DKK,  # Default currency for Stromligning
                "timezone": "Europe/Copenhagen",
                "area": "DK1",  # Default area
            }
        )

        # Extract additional metadata
        if isinstance(data, dict):
            # Extract price area if available
            if "priceArea" in data:
                metadata["price_area"] = data["priceArea"]
                metadata["area"] = data["priceArea"]

            # Check for price components and structure
            component_types = set()
            if "prices" in data and isinstance(data["prices"], list) and data["prices"]:
                # Check the first price entry to determine the data structure
                first_price = data["prices"][0]

                # Check if details are available
                if "details" in first_price and isinstance(
                    first_price["details"], dict
                ):
                    metadata["has_details"] = True

                    # Extract component types from details
                    for component_name in first_price["details"].keys():
                        component_types.add(component_name)

                        # Check for nested components (like transmission)
                        component_data = first_price["details"][component_name]
                        if isinstance(component_data, dict):
                            for sub_name in component_data.keys():
                                if sub_name not in ("value", "vat", "total", "unit"):
                                    component_types.add(f"{component_name}.{sub_name}")

            if component_types:
                metadata["component_types"] = list(component_types)

            # Extract additional supplier info if available
            if "supplier" in data:
                metadata["supplier"] = data["supplier"]
            if "company" in data:
                metadata["company"] = data["company"]

        return metadata

    def _parse_price_list(self, prices: List[Dict], result: Dict[str, Any]) -> None:
        """Read the spot price, which is all that the other sources have too.

        Args:
            prices: List of price data
            result: Result dictionary to update
        """
        for price_data in prices:
            try:
                key = datetime.fromisoformat(price_data["date"]).isoformat()
                spot_price = float(price_data["details"]["electricity"]["value"])
            except (KeyError, TypeError, ValueError) as e:
                _LOGGER.debug(f"Skipping price item {price_data}: {e!r}")
                continue
            result["interval_raw"][key] = spot_price

    def parse_tariffs(self, raw_data: Dict[str, Any]) -> Dict[str, float]:
        """Add up the grid tariff, Energinet's tariffs and the electricity tax.

        Args:
            raw_data: Hourly API response for a grid company

        Returns:
            Dictionary of tariffs per interval in DKK/kWh, without VAT
        """
        tariffs = {}
        for price_data in raw_data["prices"]:
            details = price_data["details"]
            parts = [
                details["distribution"],
                details["transmission"]["systemTariff"],
                details["transmission"]["netTariff"],
                details["electricityTax"],
            ]
            key = datetime.fromisoformat(price_data["date"]).isoformat()
            tariffs[key] = sum(part["value"] for part in parts)
        return convert_to_target_intervals(tariffs, 60)

    def _parse_timestamp(self, timestamp_str: str) -> Optional[datetime]:
        """Parse timestamp from Stromligning format.

        Args:
            timestamp_str: Timestamp string

        Returns:
            Parsed datetime or None if parsing fails
        """
        try:
            # Try ISO format
            return datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            # Try common Stromligning formats
            formats = [
                "%Y-%m-%dT%H:%M:%S",  # ISO without timezone
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M",
                "%Y-%m-%dT%H",  # Date with hour only
            ]

            for fmt in formats:
                try:
                    return datetime.strptime(timestamp_str, fmt)
                except (ValueError, TypeError):
                    continue

            _LOGGER.warning(f"Failed to parse timestamp: {timestamp_str}")
            return None

    def _get_current_price(self, interval_raw: Dict[str, float]) -> Optional[float]:
        """Get current interval price.

        Args:
            interval_raw: Dictionary of raw interval prices

        Returns:
            Current interval price or None if not available
        """
        if not interval_raw:
            return None

        now = datetime.now(timezone.utc)
        current_hour = now.replace(minute=0, second=0, microsecond=0)
        current_interval_key = current_hour.isoformat()

        return interval_raw.get(current_interval_key)

    def _get_next_interval_price(
        self, interval_raw: Dict[str, float]
    ) -> Optional[float]:
        """Get next interval price.

        Args:
            interval_raw: Dictionary of raw interval prices

        Returns:
            Next interval price or None if not available
        """
        if not interval_raw:
            return None

        now = datetime.now(timezone.utc)
        next_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        next_interval_key = next_hour.isoformat()

        return interval_raw.get(next_interval_key)
