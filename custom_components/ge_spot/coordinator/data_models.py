"""Data models for price data with computed properties.

This module implements a compute-on-demand architecture where only source data
is stored in cache, and all metadata/statistics are computed as properties.
This eliminates cache coherency bugs and simplifies maintenance.

Core Principle: Single Source of Truth
- Store ONLY immutable source data (interval prices, metadata)
- Compute EVERYTHING else on-demand (validity, statistics, flags)
- Migration logic in ONE place: migrate_to_new_day()
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from homeassistant.util import dt as dt_util

from ..api.base.data_structure import PriceStatistics
from ..const.sources import Source
from ..const.time import TimeInterval
from .data_validity import DataValidity, calculate_data_validity

_LOGGER = logging.getLogger(__name__)


@dataclass
class IntervalPriceData:
    """Source data for interval prices with computed properties.

    This class stores ONLY source data in cache. All metadata is computed
    on-demand as properties, ensuring cache coherency and eliminating sync bugs.

    The key insight: If you only store raw prices and metadata, everything else
    can be calculated from that. No need to store validity, statistics, flags, etc.

    Example:
        # Create with source data
        data = IntervalPriceData(
            today_interval_prices={"14:00": 0.25, "14:15": 0.28, ...},
            tomorrow_interval_prices={"00:00": 0.20, ...},
            source="nordpool",
            area="SE3",
            _tz_service=tz_service
        )

        # Properties compute automatically
        validity = data.data_validity  # Computed from interval counts
        stats = data.statistics  # Computed from price values
        has_tomorrow = data.has_tomorrow_prices  # Computed from dict existence

        # Migration is trivial
        data.migrate_to_new_day()  # Properties auto-update!
    """

    # ========== SOURCE DATA (stored in cache) ==========

    # Price data - the core source of truth
    today_interval_prices: Dict[str, float] = field(default_factory=dict)
    tomorrow_interval_prices: Dict[str, float] = field(default_factory=dict)
    today_raw_prices: Dict[str, float] = field(default_factory=dict)
    tomorrow_raw_prices: Dict[str, float] = field(default_factory=dict)

    # Export/Production price data (for prosumers selling electricity)
    # Calculated from spot prices using: (spot × multiplier + offset) × (1 + export_vat)
    export_today_prices: Dict[str, float] = field(default_factory=dict)
    export_tomorrow_prices: Dict[str, float] = field(default_factory=dict)
    export_enabled: bool = False  # Whether export prices are calculated

    # Source metadata
    source: str = ""
    area: str = ""
    source_currency: str = "EUR"
    target_currency: str = "SEK"
    source_timezone: str = "UTC"
    target_timezone: str = "UTC"

    # Currency conversion data
    ecb_rate: Optional[float] = None
    ecb_updated: Optional[str] = None

    # Display configuration
    vat_rate: float = 0.0
    vat_included: bool = False
    display_unit: str = "EUR/kWh"

    # Price-affecting config actually applied when these prices were computed.
    # Lets fetch_data detect an option change and reprocess instead of serving a
    # stale, fully-baked cache (otherwise VAT/multiplier/tariff/tax edits would
    # only take effect after an HA restart).
    applied_vat_rate: float = 0.0
    applied_include_vat: bool = False
    applied_import_multiplier: float = 1.0
    applied_additional_tariff: float = 0.0
    applied_energy_tax: float = 0.0

    # Timestamps
    fetched_at: Optional[str] = None
    last_updated: Optional[str] = None

    # Migration tracking
    migrated_from_tomorrow: bool = False
    original_cache_date: Optional[str] = None

    # Fallback information
    attempted_sources: list = field(default_factory=list)
    fallback_sources: list = field(default_factory=list)
    using_cached_data: bool = False
    _validated_sources: list = field(
        default_factory=list
    )  # Sources validated by health check
    _failed_sources: Dict[str, Any] = field(
        default_factory=dict
    )  # Failed sources with details

    # Error tracking
    _error: Optional[str] = None  # Error message from last fetch attempt
    _error_code: Optional[str] = None  # Error code for categorization
    _consecutive_failures: int = field(default=0)  # Number of consecutive failures
    _all_attempted_sources: list = field(default_factory=list)  # All sources tried

    # Attribution (for sources requiring it)
    data_source_attribution: Optional[str] = None

    # Raw API data (for debugging)
    raw_data: Optional[Dict[str, Any]] = None
    raw_interval_prices_original: Optional[Dict[str, float]] = None

    # Timezone service (NOT serialized to cache)
    _tz_service: Optional[Any] = field(default=None, repr=False, compare=False)

    # ========== COMPUTED PROPERTIES (NOT stored in cache) ==========

    @property
    def data_validity(self) -> DataValidity:
        """Calculate data validity from interval prices.

        Always computed fresh from source data, ensuring accuracy.
        This eliminates the Issue #44 bug where validity wasn't recalculated
        after midnight migration.

        Returns:
            DataValidity object with computed fields
        """
        if not self._tz_service:
            _LOGGER.warning(
                "Cannot calculate data_validity without timezone service. "
                "Returning empty validity."
            )
            return DataValidity()

        try:
            now = dt_util.now()
            current_interval_key = self._tz_service.get_current_interval_key()

            return calculate_data_validity(
                interval_prices=self.today_interval_prices,
                tomorrow_interval_prices=self.tomorrow_interval_prices,
                now=now,
                current_interval_key=current_interval_key,
                target_timezone=self.target_timezone,
            )
        except Exception as e:
            _LOGGER.error(f"Error calculating data_validity: {e}", exc_info=True)
            return DataValidity()

    @property
    def statistics(self) -> PriceStatistics:
        """Calculate statistics from today's prices.

        Computed on-demand from interval prices, always accurate.

        Returns:
            PriceStatistics with avg, min, max
        """
        if not self.today_interval_prices:
            return PriceStatistics()

        try:
            prices = list(self.today_interval_prices.values())

            # Find min/max with timestamps
            min_price = min(prices)
            max_price = max(prices)

            # Get timestamps for min/max
            min_timestamp = None
            max_timestamp = None
            for key, price in self.today_interval_prices.items():
                if price == min_price and min_timestamp is None:
                    min_timestamp = key
                if price == max_price and max_timestamp is None:
                    max_timestamp = key

            return PriceStatistics(
                avg=sum(prices) / len(prices),
                min=min_price,
                max=max_price,
                min_timestamp=min_timestamp,
                max_timestamp=max_timestamp,
            )
        except Exception as e:
            _LOGGER.error(f"Error calculating statistics: {e}", exc_info=True)
            return PriceStatistics()

    @property
    def tomorrow_statistics(self) -> PriceStatistics:
        """Calculate statistics from tomorrow's prices.

        Computed on-demand from tomorrow's interval prices.

        Returns:
            PriceStatistics with avg, min, max
        """
        if not self.tomorrow_interval_prices:
            return PriceStatistics()

        try:
            prices = list(self.tomorrow_interval_prices.values())

            # Find min/max with timestamps
            min_price = min(prices)
            max_price = max(prices)

            # Get timestamps for min/max
            min_timestamp = None
            max_timestamp = None
            for key, price in self.tomorrow_interval_prices.items():
                if price == min_price and min_timestamp is None:
                    min_timestamp = key
                if price == max_price and max_timestamp is None:
                    max_timestamp = key

            return PriceStatistics(
                avg=sum(prices) / len(prices),
                min=min_price,
                max=max_price,
                min_timestamp=min_timestamp,
                max_timestamp=max_timestamp,
            )
        except Exception as e:
            _LOGGER.error(f"Error calculating tomorrow_statistics: {e}", exc_info=True)
            return PriceStatistics()

    @property
    def has_tomorrow_prices(self) -> bool:
        """Check if tomorrow prices exist.

        Simple boolean check, computed from dict existence.

        Returns:
            True if tomorrow_interval_prices is non-empty
        """
        return bool(self.tomorrow_interval_prices)

    def _get_current_price(self, prices: Dict[str, float]) -> Optional[float]:
        """Get the price of the current interval.

        ComEd publishes a price 5 to 10 minutes after the fact, so each interval
        starts out with the price of the one before.
        """
        price = prices.get(self._tz_service.get_current_interval_key())
        if price is None and self.source == Source.COMED:
            price = prices.get(self._tz_service.get_previous_interval_key())
        return price

    @property
    def current_price(self) -> Optional[float]:
        """Get current interval price.

        Looks up price for the current interval key.

        Returns:
            Current price or None if not available
        """
        if not self._tz_service:
            _LOGGER.warning("Cannot get current_price without timezone service")
            return None

        try:
            return self._get_current_price(self.today_interval_prices)
        except Exception as e:
            _LOGGER.error(f"Error getting current_price: {e}", exc_info=True)
            return None

    @property
    def current_raw_price(self) -> Optional[float]:
        """Get current interval base market price (before VAT/taxes/tariffs).

        Mirrors current_price but reads the raw (pre-VAT/tariff) values, so a
        sensor can expose the underlying spot market price even when VAT and
        tariffs are configured (Issue #70).

        Returns:
            Current base market price or None if not available
        """
        if not self._tz_service:
            _LOGGER.warning("Cannot get current_raw_price without timezone service")
            return None

        try:
            return self._get_current_price(self.today_raw_prices)
        except Exception as e:
            _LOGGER.error(f"Error getting current_raw_price: {e}", exc_info=True)
            return None

    @property
    def next_interval_price(self) -> Optional[float]:
        """Get next interval price.

        Looks up price for the next interval key.

        Returns:
            Next interval price or None if not available
        """
        if not self._tz_service:
            _LOGGER.warning("Cannot get next_interval_price without timezone service")
            return None

        try:
            next_key = self._tz_service.get_next_interval_key()
            # Check today first, then tomorrow
            price = self.today_interval_prices.get(next_key)
            if price is None:
                price = self.tomorrow_interval_prices.get(next_key)
            return price
        except Exception as e:
            _LOGGER.error(f"Error getting next_interval_price: {e}", exc_info=True)
            return None

    @property
    def current_interval_key(self) -> Optional[str]:
        """Get current interval key.

        Returns:
            Current interval key (e.g., "14:15") or None
        """
        if not self._tz_service:
            return None

        try:
            return self._tz_service.get_current_interval_key()
        except Exception as e:
            _LOGGER.error(f"Error getting current_interval_key: {e}", exc_info=True)
            return None

    @property
    def next_interval_key(self) -> Optional[str]:
        """Get next interval key.

        Returns:
            Next interval key (e.g., "14:30") or None
        """
        if not self._tz_service:
            return None

        try:
            return self._tz_service.get_next_interval_key()
        except Exception as e:
            _LOGGER.error(f"Error getting next_interval_key: {e}", exc_info=True)
            return None

    @property
    def tomorrow_valid(self) -> bool:
        """Check if tomorrow's data is valid.

        Computed from tomorrow interval count against expected intervals per day.

        Returns:
            True if tomorrow has expected number of intervals
        """
        if not self.tomorrow_interval_prices:
            return False

        actual_intervals = len(self.tomorrow_interval_prices)

        # Allow for DST transitions: spring-forward days are shorter and
        # fall-back days longer than a normal day (config-driven via TimeInterval).
        return (
            TimeInterval.get_intervals_per_day_dst_spring()
            <= actual_intervals
            <= TimeInterval.get_intervals_per_day_dst_fall()
        )

    @property
    def export_current_price(self) -> Optional[float]:
        """Get current export price.

        Returns:
            Current export price or None if not available/enabled
        """
        if not self.export_enabled or not self._tz_service:
            return None

        try:
            return self._get_current_price(self.export_today_prices)
        except Exception as e:
            _LOGGER.error(f"Error getting export_current_price: {e}", exc_info=True)
            return None

    @property
    def export_next_interval_price(self) -> Optional[float]:
        """Get next interval export price.

        Returns:
            Next export price or None if not available/enabled
        """
        if not self.export_enabled or not self._tz_service:
            return None

        try:
            next_key = self._tz_service.get_next_interval_key()
            price = self.export_today_prices.get(next_key)
            if price is None:
                price = self.export_tomorrow_prices.get(next_key)
            return price
        except Exception as e:
            _LOGGER.error(
                f"Error getting export_next_interval_price: {e}", exc_info=True
            )
            return None

    @property
    def export_statistics(self) -> PriceStatistics:
        """Calculate statistics from today's export prices.

        Returns:
            PriceStatistics with avg, min, max for export prices
        """
        if not self.export_enabled or not self.export_today_prices:
            return PriceStatistics()

        try:
            prices = list(self.export_today_prices.values())

            min_price = min(prices)
            max_price = max(prices)

            min_timestamp = None
            max_timestamp = None
            for key, price in self.export_today_prices.items():
                if price == min_price and min_timestamp is None:
                    min_timestamp = key
                if price == max_price and max_timestamp is None:
                    max_timestamp = key

            return PriceStatistics(
                avg=sum(prices) / len(prices),
                min=min_price,
                max=max_price,
                min_timestamp=min_timestamp,
                max_timestamp=max_timestamp,
            )
        except Exception as e:
            _LOGGER.error(f"Error calculating export_statistics: {e}", exc_info=True)
            return PriceStatistics()

    @property
    def export_tomorrow_statistics(self) -> PriceStatistics:
        """Calculate statistics from tomorrow's export prices.

        Returns:
            PriceStatistics with avg, min, max for tomorrow's export prices
        """
        if not self.export_enabled or not self.export_tomorrow_prices:
            return PriceStatistics()

        try:
            prices = list(self.export_tomorrow_prices.values())

            min_price = min(prices)
            max_price = max(prices)

            min_timestamp = None
            max_timestamp = None
            for key, price in self.export_tomorrow_prices.items():
                if price == min_price and min_timestamp is None:
                    min_timestamp = key
                if price == max_price and max_timestamp is None:
                    max_timestamp = key

            return PriceStatistics(
                avg=sum(prices) / len(prices),
                min=min_price,
                max=max_price,
                min_timestamp=min_timestamp,
                max_timestamp=max_timestamp,
            )
        except Exception as e:
            _LOGGER.error(
                f"Error calculating export_tomorrow_statistics: {e}", exc_info=True
            )
            return PriceStatistics()

    # ========== METHODS ==========

    def migrate_to_new_day(self) -> None:
        """Migrate tomorrow's data to today after midnight.

        This is the ONLY place migration logic exists.
        All properties automatically update after this method runs.

        This eliminates the Issue #44 bug where data_validity wasn't
        recalculated after migration - now it's ALWAYS computed fresh.
        """
        _LOGGER.debug(
            f"[{self.area}] Migrating tomorrow data to today. "
            f"Before: today={len(self.today_interval_prices)}, "
            f"tomorrow={len(self.tomorrow_interval_prices)}"
        )

        # Move tomorrow → today
        self.today_interval_prices = self.tomorrow_interval_prices.copy()
        self.today_raw_prices = self.tomorrow_raw_prices.copy()

        # Clear tomorrow
        self.tomorrow_interval_prices = {}
        self.tomorrow_raw_prices = {}

        # Migrate export prices too
        if self.export_enabled:
            self.export_today_prices = self.export_tomorrow_prices.copy()
            self.export_tomorrow_prices = {}

        # Mark as migrated
        self.migrated_from_tomorrow = True
        self.last_updated = dt_util.now().isoformat()

        _LOGGER.debug(
            f"[{self.area}] Migration complete. "
            f"After: today={len(self.today_interval_prices)}, "
            f"tomorrow={len(self.tomorrow_interval_prices)}"
        )

        # That's it! All properties (data_validity, statistics, etc.)
        # automatically recalculate from the new source data.

    def to_cache_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for cache storage.

        Returns ONLY source data, not computed properties.
        This is what gets stored in .storage/ files.

        Returns:
            Dictionary with source data only
        """
        return {
            # Price data (source of truth)
            "today_interval_prices": self.today_interval_prices,
            "tomorrow_interval_prices": self.tomorrow_interval_prices,
            "today_raw_prices": self.today_raw_prices,
            "tomorrow_raw_prices": self.tomorrow_raw_prices,
            # Export/Production price data
            "export_today_prices": self.export_today_prices,
            "export_tomorrow_prices": self.export_tomorrow_prices,
            "export_enabled": self.export_enabled,
            # Source metadata
            "source": self.source,
            "area": self.area,
            "source_currency": self.source_currency,
            "target_currency": self.target_currency,
            "source_timezone": self.source_timezone,
            "target_timezone": self.target_timezone,
            # Conversion data
            "ecb_rate": self.ecb_rate,
            "ecb_updated": self.ecb_updated,
            # Display configuration
            "vat_rate": self.vat_rate,
            "vat_included": self.vat_included,
            "display_unit": self.display_unit,
            # Applied price-affecting config (for cache invalidation on change)
            "applied_vat_rate": self.applied_vat_rate,
            "applied_include_vat": self.applied_include_vat,
            "applied_import_multiplier": self.applied_import_multiplier,
            "applied_additional_tariff": self.applied_additional_tariff,
            "applied_energy_tax": self.applied_energy_tax,
            # Timestamps
            "fetched_at": self.fetched_at,
            "last_updated": self.last_updated,
            # Migration tracking
            "migrated_from_tomorrow": self.migrated_from_tomorrow,
            "original_cache_date": self.original_cache_date,
            # Fallback information
            "attempted_sources": self.attempted_sources,
            "fallback_sources": self.fallback_sources,
            "using_cached_data": self.using_cached_data,
            "_validated_sources": self._validated_sources,
            "_failed_sources": self._failed_sources,
            # Error tracking
            "_error": self._error,
            "_error_code": self._error_code,
            "_consecutive_failures": self._consecutive_failures,
            "_all_attempted_sources": self._all_attempted_sources,
            # Attribution
            "data_source_attribution": self.data_source_attribution,
            # Raw data
            "raw_data": self.raw_data,
            "raw_interval_prices_original": self.raw_interval_prices_original,
        }

    @classmethod
    def from_cache_dict(
        cls, data: Dict[str, Any], tz_service: Optional[Any] = None
    ) -> "IntervalPriceData":
        """Create from cache dictionary.

        Converts stored cache data back into an IntervalPriceData instance.

        Args:
            data: Dictionary from cache (source data only)
            tz_service: Timezone service for computing properties

        Returns:
            IntervalPriceData instance
        """
        return cls(
            # Price data
            today_interval_prices=data.get("today_interval_prices", {}),
            tomorrow_interval_prices=data.get("tomorrow_interval_prices", {}),
            today_raw_prices=data.get("today_raw_prices", {}),
            tomorrow_raw_prices=data.get("tomorrow_raw_prices", {}),
            # Export/Production price data
            export_today_prices=data.get("export_today_prices", {}),
            export_tomorrow_prices=data.get("export_tomorrow_prices", {}),
            export_enabled=data.get("export_enabled", False),
            # Source metadata
            source=data.get("source", ""),
            area=data.get("area", ""),
            source_currency=data.get("source_currency", "EUR"),
            target_currency=data.get("target_currency", "SEK"),
            source_timezone=data.get("source_timezone", "UTC"),
            target_timezone=data.get("target_timezone", "UTC"),
            # Conversion data
            ecb_rate=data.get("ecb_rate"),
            ecb_updated=data.get("ecb_updated"),
            # Display configuration
            vat_rate=data.get("vat_rate", 0.0),
            vat_included=data.get("vat_included", False),
            display_unit=data.get("display_unit", "EUR/kWh"),
            # Applied price-affecting config (for cache invalidation on change)
            applied_vat_rate=data.get("applied_vat_rate", 0.0),
            applied_include_vat=data.get("applied_include_vat", False),
            applied_import_multiplier=data.get("applied_import_multiplier", 1.0),
            applied_additional_tariff=data.get("applied_additional_tariff", 0.0),
            applied_energy_tax=data.get("applied_energy_tax", 0.0),
            # Timestamps
            fetched_at=data.get("fetched_at"),
            last_updated=data.get("last_updated"),
            # Migration tracking
            migrated_from_tomorrow=data.get("migrated_from_tomorrow", False),
            original_cache_date=data.get("original_cache_date"),
            # Fallback information
            attempted_sources=data.get("attempted_sources", []),
            fallback_sources=data.get("fallback_sources", []),
            using_cached_data=data.get("using_cached_data", False),
            _validated_sources=data.get("_validated_sources", []),
            _failed_sources=data.get("_failed_sources", {}),
            # Error tracking
            _error=data.get("_error"),
            _error_code=data.get("_error_code"),
            _consecutive_failures=data.get("_consecutive_failures", 0),
            _all_attempted_sources=data.get("_all_attempted_sources", []),
            # Attribution
            data_source_attribution=data.get("data_source_attribution"),
            # Raw data
            raw_data=data.get("raw_data"),
            raw_interval_prices_original=data.get("raw_interval_prices_original"),
            # Timezone service (for property computation)
            _tz_service=tz_service,
        )

    def __repr__(self) -> str:
        """String representation for debugging."""
        return (
            f"IntervalPriceData("
            f"area={self.area}, "
            f"source={self.source}, "
            f"today_intervals={len(self.today_interval_prices)}, "
            f"tomorrow_intervals={len(self.tomorrow_interval_prices)}, "
            f"migrated={self.migrated_from_tomorrow})"
        )
