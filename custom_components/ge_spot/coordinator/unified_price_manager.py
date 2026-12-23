"""Unified Price Manager for ge-spot integration."""

import logging
import random
from datetime import timedelta, datetime, date
from typing import Any, Dict, Optional, List
import asyncio  # Added for rate limiting

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const.config import Config
from ..const.sources import Source
from ..const.defaults import Defaults
from ..const.display import DisplayUnit
from ..const.network import Network
from ..const.time import TimeInterval, ValidationRetry, DSTTransitionType
from ..const.errors import Errors, ErrorDetails, PriceFetchError
from ..api import get_sources_for_region
from ..timezone.service import TimezoneService  # Added import
from ..utils.exchange_service import ExchangeRateService, get_exchange_service
from .data_processor import DataProcessor
from .fallback_manager import FallbackManager  # Import the new FallbackManager
from .cache_manager import CacheManager  # Import CacheManager
from .data_models import IntervalPriceData  # Import IntervalPriceData

# Import all API implementations here to have them available
from ..api.nordpool import NordpoolAPI
from ..api.entsoe import EntsoeAPI
from ..api.aemo import AemoAPI
from ..api.energy_charts import EnergyChartsAPI
from ..api.energi_data import EnergiDataAPI
from ..api.amber import AmberAPI
from ..api.comed import ComedAPI
from ..api.omie import OmieAPI
from ..api import stromligning
from ..api.stromligning import StromligningAPI

_LOGGER = logging.getLogger(__name__)

# Validation result constants for clarity
AUTH_ERROR = True  # Validation failed due to authentication (no retry)
NOT_AUTH_ERROR = False  # Validation failed for other reasons (will retry)

# Rate Limiting Lock
_FETCH_LOCK = asyncio.Lock()
_LAST_FETCH_TIME = {}  # Dictionary to store last fetch time per area


class UnifiedPriceManager:
    """Unified manager for price data using improved standardized APIs."""

    def __init__(
        self,
        hass: HomeAssistant,
        area: str,
        currency: str,
        config: Dict[str, Any],
    ):
        """Initialize the unified price manager.

        Args:
            hass: Home Assistant instance
            area: Area code
            currency: Currency code
            config: Configuration dictionary
        """
        self.hass = hass
        self.area = area
        self.currency = currency
        self.config = config
        self._coordinator_created_at = (
            dt_util.utcnow()
        )  # Track when coordinator was created for better rate limit messaging

        # Debug: Log config keys to diagnose API key issue
        _LOGGER.debug(
            f"UnifiedPriceManager init for {area}: config keys={list(config.keys())}, "
            f"api_key={'PRESENT' if config.get(Config.API_KEY) or config.get('api_key') else 'MISSING'}"
        )

        # API sources and tracking
        self._supported_sources = get_sources_for_region(area)
        self._source_priority = config.get(
            Config.SOURCE_PRIORITY, Source.DEFAULT_PRIORITY
        )
        self._active_source = None
        self._attempted_sources = (
            []
        )  # Sources attempted in last fetch (from FallbackManager)
        self._all_attempted_sources = (
            []
        )  # All sources attempted including validation (complete history for debugging)
        self._fallback_sources = []  # Keep track of sources used as fallback
        self._using_cached_data = False

        # Track failed sources for implicit validation
        # Dict[str, datetime] - Maps source name to last failure time (None = never failed or succeeded after failure)
        self._failed_sources = {}
        # Single flag for health check task (replaces per-source retry tracking)
        self._health_check_scheduled = False
        self._health_check_task: Optional[asyncio.Task] = (
            None  # Reference to health check task for lifecycle management
        )
        self._last_health_check = None  # datetime of last health check
        self._last_check_window = None  # Track last window hour checked (e.g. 0 or 13)
        self._health_check_in_progress = (
            False  # Track when health check is actively running
        )

        # Services and utilities
        self._tz_service = TimezoneService(
            hass=hass, area=area, config=config
        )  # Initialize with all parameters
        self._fallback_manager = FallbackManager()
        self._cache_manager = CacheManager(
            hass=hass, config=config
        )  # Instantiate CacheManager
        # Set timezone service on cache manager for midnight migration validity recalculation
        self._cache_manager._timezone_service = self._tz_service
        self._exchange_service: ExchangeRateService | None = (
            None  # Initialize exchange service attribute
        )

        # Data processor
        self._data_processor = DataProcessor(
            hass,
            area,
            currency,
            config,
            self._tz_service,  # Pass the instantiated service
            self,  # Pass self to DataProcessor, it will get exchange_service later
        )
        # Store rate limiter context information instead of creating an instance
        # Rate limiting is now handled by a simple lock and timestamp check
        # self._rate_limiter_context = f\"unified_price_manager_{area}\"

        # API request tracking
        self._last_api_fetch = None
        self._next_scheduled_fetch = None
        # self._last_data = None # Replaced by CacheManager
        self._consecutive_failures = 0

        # Display settings - explicitly ensure display_unit is set from config with strong default
        # This is crucial for proper operation with selected display units
        if Config.DISPLAY_UNIT in config:
            self.display_unit = config[Config.DISPLAY_UNIT]
            _LOGGER.debug(
                f"Using explicitly configured display_unit from config: {self.display_unit}"
            )
        else:
            self.display_unit = Defaults.DISPLAY_UNIT
            _LOGGER.warning(
                f"No display_unit in config for {area}, using default: {self.display_unit}"
            )

        # Set use_subunit based on display_unit - crucial for proper unit conversion
        self.use_subunit = self.display_unit == DisplayUnit.CENTS
        _LOGGER.debug(
            f"UnifiedPriceManager initialized for {area} with display_unit={self.display_unit}, use_subunit={self.use_subunit}"
        )

        # VAT is already stored as a decimal rate (e.g., 0.25 for 25%), not as a percentage
        self.vat_rate = config.get(Config.VAT, Defaults.VAT)
        self.include_vat = config.get(Config.INCLUDE_VAT, Defaults.INCLUDE_VAT)

        # Configure source priorities and API class mappings
        self._configure_sources()

        # Grid company whose tariffs go on top of every source's spot price
        self._supplier = (
            config.get(Config.CONF_STROMLIGNING_SUPPLIER)
            if Source.STROMLIGNING in self._source_priority
            else None
        )
        self._tariffs_updated = self._tariffs_asked = dt_util.utc_from_timestamp(0)
        self._tariff_failures = 0

    def is_in_grace_period(self) -> bool:
        """Check if we're within the grace period after coordinator creation.

        During the grace period (first 5 minutes after reload/startup), we're more
        lenient with validation failures and rate limiting to avoid clearing sensors
        unnecessarily.

        Returns:
            True if within grace period, False otherwise
        """
        try:
            now = dt_util.utcnow()
            time_since_creation = now - self._coordinator_created_at
            grace_period = timedelta(minutes=Network.Defaults.GRACE_PERIOD_MINUTES)
            return time_since_creation < grace_period
        except (TypeError, AttributeError):
            # If anything fails, assume no grace period
            return False

    def _configure_sources(self):
        """Configure source priorities and API class mappings."""
        # Filter source_priority to only include supported sources for this area
        self._source_priority = [
            s for s in self._source_priority if s in self._supported_sources
        ]

        # If no sources remain after filtering, use all supported sources for this area
        if not self._source_priority:
            _LOGGER.warning(
                "No configured sources are supported for area %s. Using all supported sources: %s",
                self.area,
                self._supported_sources,
            )
            self._source_priority = self._supported_sources
        elif not self._source_priority:
            _LOGGER.error("No sources configured or supported for area %s.", self.area)

        # Map source names to their API classes
        self._source_api_map = {
            Source.NORDPOOL: NordpoolAPI,
            Source.ENTSOE: EntsoeAPI,
            Source.AEMO: AemoAPI,
            Source.ENERGY_CHARTS: EnergyChartsAPI,
            Source.ENERGI_DATA_SERVICE: EnergiDataAPI,
            Source.AMBER: AmberAPI,
            Source.COMED: ComedAPI,
            Source.OMIE: OmieAPI,
            Source.STROMLIGNING: StromligningAPI,
            # Add other API classes here
        }

        # Build ordered list of API classes based on priority
        self._api_classes = []
        for source in self._source_priority:
            if source in self._source_api_map:
                self._api_classes.append(self._source_api_map[source])
            else:
                _LOGGER.warning(
                    "Source '%s' configured but no matching API class found.", source
                )

        # Log configured sources using SOURCE_TYPE class attribute
        configured_source_names = [cls.SOURCE_TYPE for cls in self._api_classes]
        _LOGGER.debug(
            f"Configured sources for area {self.area}: {configured_source_names}"
        )

    def get_validated_sources(self) -> List[str]:
        """Get list of validated source names (sources that succeeded at least once)."""
        return sorted(
            [
                src
                for src, last_fail in self._failed_sources.items()
                if last_fail
                is None  # None = never failed OR succeeded after last failure
            ]
        )

    def get_disabled_sources(self) -> List[str]:
        """Get list of disabled source names (sources that failed recently)."""
        now = dt_util.now()
        return sorted(
            [
                src
                for src, last_fail in self._failed_sources.items()
                if last_fail is not None and now < self._source_retry_at(last_fail)
            ]
        )

    def get_enabled_sources(self) -> List[str]:
        """Get list of currently enabled source names."""
        all_sources = [cls.SOURCE_TYPE for cls in self._api_classes]
        disabled = self.get_disabled_sources()
        return sorted([s for s in all_sources if s not in disabled])

    def get_failed_source_details(self) -> List[Dict[str, Any]]:
        """Get detailed information about failed sources.

        Returns:
            List of dicts with source name, failure time, and retry time
        """
        failed_details = []

        for source_name, failure_time in self._failed_sources.items():
            if failure_time is not None:  # Source has failed
                # Keep expired retry deadlines stable across sensor state writes.
                next_check = self._source_retry_at(failure_time)

                failed_details.append(
                    {
                        "source": source_name,
                        "failed_at": failure_time.isoformat(),
                        "retry_at": next_check.isoformat() if next_check else None,
                    }
                )

        return sorted(failed_details, key=lambda x: x["source"])

    def _source_retry_at(self, failure_time: datetime) -> datetime:
        """Allow a failed provider to recover without waiting for a daily check."""
        return failure_time + timedelta(
            minutes=Network.Defaults.MIN_UPDATE_INTERVAL_MINUTES
        )

    def _mark_source_attempted(self, source_name: str):
        """Track that a source was attempted.

        This tracks ALL source attempts including validation, not just FallbackManager attempts.
        Used for comprehensive debugging and error reporting.

        Args:
            source_name: Name of the source that was attempted
        """
        if source_name not in self._all_attempted_sources:
            self._all_attempted_sources.append(source_name)
            _LOGGER.debug(f"[{self.area}] Tracking source attempt: '{source_name}'")

    def _calculate_next_health_check(self, from_time: datetime) -> Optional[datetime]:
        """Calculate when the next health check will occur.

        Returns the start of the next special hour window.
        """
        current_hour = from_time.hour
        today = from_time.date()

        # Check windows for today
        for start, end in Network.Defaults.SPECIAL_HOUR_WINDOWS:
            if current_hour < start:
                # Haven't reached this window yet today
                return from_time.replace(hour=start, minute=0, second=0, microsecond=0)

        # All windows passed for today, use first window tomorrow
        if Network.Defaults.SPECIAL_HOUR_WINDOWS:
            first_window_start = Network.Defaults.SPECIAL_HOUR_WINDOWS[0][0]
            tomorrow = today + timedelta(days=1)
            return from_time.replace(
                year=tomorrow.year,
                month=tomorrow.month,
                day=tomorrow.day,
                hour=first_window_start,
                minute=0,
                second=0,
                microsecond=0,
            )

        return None

    async def _ensure_exchange_service(self):
        """Ensure the exchange service is initialized."""
        if self._exchange_service is None:
            # Use the singleton helper to get/create the service
            self._exchange_service = await get_exchange_service(
                session=async_get_clientsession(self.hass), hass=self.hass
            )
            # Pass the initialized service to the data processor if it expects it
            # Assuming DataProcessor needs the actual service instance:
            if hasattr(self._data_processor, "_exchange_service"):
                self._data_processor._exchange_service = self._exchange_service
            else:
                _LOGGER.warning(
                    "DataProcessor does not have _exchange_service attribute to set."
                )

    async def _ensure_tariffs(self) -> None:
        """Get the tariffs of the configured grid company, once a day.

        Until they are there, the user's own tariff and tax count.
        """
        if not self._supplier:
            return
        now = dt_util.utcnow()
        known = self._data_processor.tariffs
        covered = stromligning.covers_now(known)
        if covered:
            self._tariff_failures = 0
            pause = timedelta(days=1)
        else:
            pause = timedelta(
                minutes=Network.Defaults.MISSING_HOURS_RETRY_INTERVAL_MINUTES
            )
        if now < self._tariffs_asked + pause:
            return
        self._tariffs_asked = now

        session = async_get_clientsession(self.hass)
        try:
            if not known and not await stromligning.validate_supplier(
                self._supplier, self.area, session
            ):
                _LOGGER.warning(
                    "[%s] Strømligning has no supplier '%s' in this price area. No "
                    "tariffs are added until the supplier ID is changed in the options.",
                    self.area,
                    self._supplier,
                )
                self._supplier = None
                return
            tariffs = await stromligning.fetch_tariffs(
                self._supplier, self.area, session
            )
        except PriceFetchError as e:
            # A failed renewal costs nothing while the known tariffs last
            if not covered:
                self._tariff_failures += 1
            sustained = self._tariff_failures == Network.Defaults.RETRY_COUNT
            _LOGGER.log(
                logging.WARNING if sustained else logging.DEBUG,
                "[%s] Could not get the tariffs from Strømligning, retrying: %s",
                self.area,
                e,
            )
            return

        self._tariff_failures = 0
        # Without its forecast the answer ends before the known tariffs do
        oldest = (now - timedelta(days=2)).isoformat()
        self._data_processor.tariffs = {
            key: value for key, value in (known | tariffs).items() if key > oldest
        }
        self._tariffs_updated = dt_util.utcnow()

    async def _schedule_health_check(self, run_immediately: bool = False):
        """Schedule daily health check for ALL sources during special hours.

        Validates all configured sources once per window per day during special hour windows.
        Uses FallbackManager's exponential backoff for each source independently.

        Args:
            run_immediately: If True, runs validation immediately on first call (for boot-time validation)
        """
        import random

        # Run immediately in background if requested (non-blocking)
        if run_immediately:
            # Add delay to let HA finish booting
            await asyncio.sleep(10)
            _LOGGER.debug(
                f"[{self.area}] Running immediate health check in background "
                f"(validating {len(self._api_classes)} sources)"
            )
            try:
                await self._validate_all_sources()
                self._last_health_check = dt_util.now()
            except Exception as e:
                _LOGGER.error(f"[{self.area}] Health check failed: {e}", exc_info=True)

        while True:
            now = dt_util.now()
            current_hour = now.hour

            # Find which window we're in (if any)
            current_window_start = None
            for start, end in Network.Defaults.SPECIAL_HOUR_WINDOWS:
                if start <= current_hour < end:
                    current_window_start = start
                    break

            # Check if we should run health check:
            # - We're in a window AND
            # - Either we never checked, OR we checked a different window
            should_check = (
                current_window_start is not None
                and self._last_check_window != current_window_start
            )

            if should_check:
                # Random delay within current hour to spread load
                delay_seconds = random.randint(
                    0, ValidationRetry.MAX_RANDOM_DELAY_SECONDS
                )
                window_end = current_window_start + 1  # Get end hour for this window
                for start, end in Network.Defaults.SPECIAL_HOUR_WINDOWS:
                    if start == current_window_start:
                        window_end = end
                        break

                _LOGGER.debug(
                    f"[{self.area}] Daily health check starting in {delay_seconds}s "
                    f"(window: {current_window_start:02d}:00-{window_end:02d}:00, "
                    f"validating {len(self._api_classes)} sources)"
                )
                await asyncio.sleep(delay_seconds)

                # Validate ALL sources
                await self._validate_all_sources()

                # Mark this window as checked
                self._last_check_window = current_window_start
                self._last_health_check = now

                _LOGGER.debug(
                    f"[{self.area}] Health check complete for window {current_window_start:02d}:00"
                )

            # Sleep 15 minutes and check again (faster than 1 hour)
            # This ensures we don't miss window transitions
            await asyncio.sleep(900)  # 15 minutes

    async def _validate_all_sources(self):
        """Validate ALL configured sources independently.

        Unlike normal fetch (stops at first success), this tries EVERY source
        to get complete health status. Each source is tested with exponential
        backoff (5s → 15s → 45s) via FallbackManager logic.
        """
        now = dt_util.now()
        results = {"validated": [], "failed": []}

        _LOGGER.debug(
            f"[{self.area}] Starting health check for {len(self._api_classes)} sources"
        )

        # Set flag to bypass rate limiting during health check
        self._health_check_in_progress = True

        try:
            session = async_get_clientsession(self.hass)

            for api_class in self._api_classes:
                source_name = api_class.SOURCE_TYPE

                # Track that we're attempting this source
                self._mark_source_attempted(source_name)

                try:
                    # Create API instance with correct parameters (same as normal fetch)
                    api_instance = api_class(
                        config=self.config,
                        session=session,
                        timezone_service=self._tz_service,
                    )

                    # Try fetching with FallbackManager's exponential backoff
                    # Pass single source to FallbackManager
                    result = await self._fallback_manager.fetch_with_fallback(
                        api_instances=[api_instance],
                        area=self.area,
                        reference_time=now,
                        session=session,
                    )

                    # Check if source returned valid data
                    if result and result.get("raw_data"):
                        # Success - clear failure timestamp
                        self._failed_sources[source_name] = None
                        results["validated"].append(source_name)
                        _LOGGER.debug(
                            f"[{self.area}] Health check: '{source_name}' ✓ validated"
                        )
                    else:
                        # No data - mark as failed
                        self._failed_sources[source_name] = now
                        results["failed"].append(source_name)

                        # Count validated sources for user context
                        validated_count = len(
                            [s for s in self._failed_sources.values() if s is None]
                        )
                        _LOGGER.debug(
                            f"[{self.area}] Health check: '{source_name}' ✗ no data returned. "
                            f"Will retry after the source cooldown. "
                            f"({validated_count} other source(s) available)"
                        )

                except Exception as e:
                    # Error - mark as failed
                    self._failed_sources[source_name] = now
                    results["failed"].append(source_name)

                    # Count validated sources for user context
                    validated_count = len(
                        [s for s in self._failed_sources.values() if s is None]
                    )
                    _LOGGER.warning(
                        f"[{self.area}] Health check: '{source_name}' ✗ failed: {e}. "
                        f"Will retry after the source cooldown. "
                        f"({validated_count} other source(s) available)",
                        exc_info=True,
                    )

            # Log summary
            _LOGGER.info(
                f"[{self.area}] Health check complete: "
                f"{len(results['validated'])} validated, {len(results['failed'])} failed. "
                f"Validated: {', '.join(results['validated']) or 'none'}. "
                f"Failed: {', '.join(results['failed']) or 'none'}"
            )

        finally:
            # Always clear flag when done
            self._health_check_in_progress = False

    def _price_config_changed(self, cached_price_data) -> bool:
        """Whether the current price config differs from the cached data's.

        Cached prices are fully processed (VAT/multiplier/tariff/tax baked in), so
        an option change must invalidate the cache and trigger a reprocess. Cached
        data from before this stamp existed defaults to 0.0/False/1.0, which simply
        forces one reprocess for non-default configs (self-healing).
        """
        if cached_price_data is None or self._data_processor is None:
            return False
        dp = self._data_processor
        tol = 1e-9
        try:
            return (
                abs(cached_price_data.applied_vat_rate - dp.vat_rate) > tol
                or bool(cached_price_data.applied_include_vat) != bool(dp.include_vat)
                or abs(
                    cached_price_data.applied_import_multiplier - dp.import_multiplier
                )
                > tol
                or abs(
                    cached_price_data.applied_additional_tariff - dp.additional_tariff
                )
                > tol
                or abs(cached_price_data.applied_energy_tax - dp.energy_tax) > tol
                or dt_util.parse_datetime(cached_price_data.fetched_at)
                < self._tariffs_updated
            )
        except (TypeError, AttributeError):
            # Config values not comparable (e.g. mocked in tests, or missing):
            # fail safe to serving the cache rather than forcing a refetch.
            return False

    def _today_in_target_tz(self, now: datetime) -> date:
        """Return "today" as a date in the display (target) timezone.

        Prices are split into today/tomorrow and keyed by interval in the target
        timezone (the area timezone in LOCAL_AREA mode, the HA timezone
        otherwise). Anchoring the cache lookup and the midnight rollover to that
        same timezone keeps them consistent for a user whose HA system timezone
        differs from the area/display timezone; without it the day would roll
        over at HA-system midnight rather than the displayed midnight. Falls back
        to the HA-local date if the target timezone is unavailable (e.g. tests).
        """
        target_tz = getattr(self._tz_service, "target_timezone", None)
        if target_tz is None:
            return now.date()
        try:
            return now.astimezone(target_tz).date()
        except (TypeError, ValueError, AttributeError):
            return now.date()

    async def fetch_data(self, force: bool = False) -> Dict[str, Any]:
        """Fetch price data with implicit source validation.

        Sources are validated implicitly during fetch:
        - Success → Source marked as working (failure timestamp cleared)
        - Failure → Source marked as failed, skipped until next health check validates it

        Args:
            force: Whether to force fetch even if rate limited

        Returns:
            Dictionary with processed data
        """
        now = dt_util.now()
        today_date = self._today_in_target_tz(now)  # "Today" in the display tz
        area_key = self.area  # Key for rate limiting

        # Ensure exchange service is initialized before fetching/processing
        await self._ensure_exchange_service()
        await self._ensure_tariffs()

        # --- Decision to Fetch (using DataValidity) ---
        # Get current cache status to inform fetch decision
        cached_price_data = self._cache_manager.get_data(
            area=self.area, target_date=today_date
        )

        # During special window (13:00-15:00), if cached data has "tomorrow" prices,
        # verify they're actually for tomorrow (not stale data from yesterday).
        # This prevents skipping fetch when we think we have tomorrow but it's actually old.
        if cached_price_data:
            try:
                hour = now.hour
                start_hour, end_hour = Network.Defaults.SPECIAL_HOUR_WINDOWS[1]  # 13-15
                in_tomorrow_window = start_hour <= hour < end_hour

                if in_tomorrow_window and cached_price_data.has_tomorrow_prices:
                    # Check the fetched_at timestamp to see if this cache is from today
                    if cached_price_data.fetched_at:
                        fetched_at = dt_util.parse_datetime(
                            cached_price_data.fetched_at
                        )
                        if fetched_at and fetched_at.date() < today_date:
                            # Cache is from before today - tomorrow data is stale
                            _LOGGER.debug(
                                f"[{self.area}] Cached tomorrow data is stale (fetched {fetched_at.date()}), "
                                f"clearing it to force fresh fetch"
                            )
                            # Clear tomorrow prices to force fetch
                            cached_price_data.tomorrow_interval_prices = {}
                            cached_price_data.tomorrow_raw_prices = {}
            except Exception as e:
                _LOGGER.debug(
                    f"[{self.area}] Error checking tomorrow data staleness: {e}"
                )

        # Extract data validity from cache if available
        from .data_validity import DataValidity

        data_validity = DataValidity()  # Default: no valid data

        if cached_price_data:
            # Data validity is computed automatically as a property!
            data_validity = cached_price_data.data_validity
            _LOGGER.debug(f"[{self.area}] Data validity from cache: {data_validity}")
        else:
            _LOGGER.debug(f"[{self.area}] No cached data found for decision making.")

        # Instantiate FetchDecisionMaker
        from .fetch_decision import FetchDecisionMaker

        decision_maker = FetchDecisionMaker(tz_service=self._tz_service)

        # Get last fetch time from the shared dictionary for this area
        last_fetch_for_decision = _LAST_FETCH_TIME.get(area_key)

        should_fetch_from_api, fetch_reason = decision_maker.should_fetch(
            now=now,
            last_fetch=last_fetch_for_decision,
            data_validity=data_validity,
            fetch_interval_minutes=Network.Defaults.MIN_UPDATE_INTERVAL_MINUTES,
            in_grace_period=self.is_in_grace_period(),
            is_health_check=self._health_check_in_progress,
            area=self.area,
            source=cached_price_data.source if cached_price_data else None,
        )

        # Log if health check is causing a rate limit bypass
        if should_fetch_from_api and self._health_check_in_progress:
            _LOGGER.debug(
                f"[{self.area}] Health check bypassing rate limit (reason: {fetch_reason})"
            )

        # Cached prices bake in VAT/multiplier/tariff/tax. If the current price
        # config differs from what the cache was computed with, the cache is stale
        # and must be reprocessed (otherwise option changes only take effect after
        # an HA restart). Treat this like force=True so a fresh fetch + reprocess
        # runs (which also bypasses the rate limit, avoiding a data gap).
        price_config_changed = self._price_config_changed(cached_price_data)
        if price_config_changed:
            _LOGGER.info(
                "[%s] Price config changed since cache was computed; "
                "reprocessing instead of serving stale cache.",
                self.area,
            )

        if not force and not price_config_changed and not should_fetch_from_api:
            _LOGGER.debug(f"Skipping API fetch for area {self.area}: {fetch_reason}")
            if cached_price_data:
                _LOGGER.debug("Returning cached data for %s", self.area)
                # Return cached IntervalPriceData directly - no conversion or reprocessing needed
                # The cached data is already fully processed (currency converted, VAT applied, etc.)
                # Just update the using_cached_data flag and timestamp
                from dataclasses import replace

                return replace(
                    cached_price_data,
                    using_cached_data=True,
                    last_updated=dt_util.now().isoformat(),
                )
            else:
                _LOGGER.debug(
                    "Fetch skipped for %s but no cached data available. Reason: %s",
                    self.area,
                    fetch_reason,
                )
                return await self._generate_empty_result(
                    error=f"No cache and no fetch: {fetch_reason}",
                    error_code=Errors.NO_DATA,
                )

        # Fetch data using the new FallbackManager
        try:
            # Prepare API instances - pass necessary context
            # Ensure session is created correctly
            session = async_get_clientsession(self.hass)

            # Use all configured sources - health check validates them during special windows
            # force=True bypasses failed source tracking entirely
            # On first fetch OR grace period, try ALL sources regardless of validation failures
            first_fetch = self._last_api_fetch is None and not self._attempted_sources
            in_grace_period = self.is_in_grace_period() and not self._attempted_sources

            # Debug logging for source filtering decision
            _LOGGER.debug(f"[{self.area}] Source filtering:")
            _LOGGER.debug(
                f"  - Configured sources: {[cls.SOURCE_TYPE for cls in self._api_classes]}"
            )
            _LOGGER.debug(f"  - Failed sources: {list(self._failed_sources.keys())}")
            _LOGGER.debug(f"  - First fetch: {first_fetch}")
            _LOGGER.debug(f"  - Grace period active: {in_grace_period}")
            _LOGGER.debug(f"  - Force fetch: {force}")

            enabled_api_classes = []
            for cls in self._api_classes:
                source_name = cls.SOURCE_TYPE
                last_failure = self._failed_sources.get(source_name)

                # Skip failed sources during regular fetches UNLESS:
                # - force=True (explicit override)
                # - first_fetch=True (first data fetch after init)
                # - grace period active (recently reloaded/started)
                # A short cooldown protects the provider without blocking recovery all day.
                if (
                    not force
                    and not first_fetch
                    and not in_grace_period
                    and last_failure
                    and now < self._source_retry_at(last_failure)
                ):
                    time_since_failure = (now - last_failure).total_seconds() / 60
                    _LOGGER.debug(
                        f"  - Skipping '{source_name}' (failed {time_since_failure:.1f} minutes ago)"
                    )
                    continue

                _LOGGER.debug(f"  - Including '{source_name}'")
                enabled_api_classes.append(cls)

            # Log if any sources are skipped
            if len(enabled_api_classes) < len(self._api_classes):
                disabled_count = len(self._api_classes) - len(enabled_api_classes)
                disabled_names = [
                    cls.SOURCE_TYPE
                    for cls in self._api_classes
                    if cls not in enabled_api_classes
                ]
                next_check = min(
                    self._source_retry_at(self._failed_sources[s])
                    for s in disabled_names
                )
                next_check_str = next_check.strftime("%H:%M")
                _LOGGER.debug(
                    f"[{self.area}] Skipping {disabled_count} recently failed source(s): {', '.join(disabled_names)} "
                    f"(eligible for retry at {next_check_str})"
                )
            elif first_fetch:
                _LOGGER.debug(
                    f"[{self.area}] First fetch - trying ALL {len(enabled_api_classes)} configured source(s): "
                    f"{', '.join([cls.SOURCE_TYPE for cls in enabled_api_classes])}"
                )
            elif in_grace_period:
                _LOGGER.debug(
                    f"[{self.area}] Grace period active - trying ALL {len(enabled_api_classes)} configured source(s): "
                    f"{', '.join([cls.SOURCE_TYPE for cls in enabled_api_classes])}"
                )

            api_instances = [
                cls(
                    config=self.config,
                    session=session,
                    timezone_service=self._tz_service,
                    # Pass other context if needed by base class or specific APIs
                    # hass=self.hass, # Example if HASS instance is needed
                )
                for cls in enabled_api_classes
            ]

            # --- Fetch Lock and Timestamp Update ---
            # Trust the fetch decision - it already considered rate limiting.
            # A refresh that finds every source cooling down sends no request
            # and must not restart the rate limit.
            if api_instances or not self._api_classes:
                async with _FETCH_LOCK:
                    _LOGGER.debug(
                        f"Proceeding with API fetch for area {self.area} (Reason: {fetch_reason}, Force: {force})"
                    )
                    _LAST_FETCH_TIME[area_key] = now

            if not api_instances:
                # Distinguish between "no sources configured" vs "all temporarily disabled"
                if not self._api_classes:
                    # No API classes at all - permanent configuration issue
                    _LOGGER.error(f"No API sources configured for area {self.area}")
                    self._consecutive_failures += 1
                    error_msg = ErrorDetails.get_message(
                        Errors.NO_SOURCES_CONFIGURED, area=self.area
                    )
                    # Try cache before giving up
                    cached_data = self._cache_manager.get_data(
                        area=self.area, target_date=today_date
                    )
                    if cached_data:
                        _LOGGER.warning(
                            "No APIs configured for %s, using cached data.", self.area
                        )
                        # Return cached data directly - no conversion needed
                        from dataclasses import replace

                        return replace(
                            cached_data,
                            using_cached_data=True,
                            last_updated=dt_util.now().isoformat(),
                        )
                    return await self._generate_empty_result(
                        error=error_msg, error_code=Errors.NO_SOURCES_CONFIGURED
                    )
                else:
                    # Has API classes but all are temporarily disabled due to failures
                    next_check = min(
                        self._source_retry_at(self._failed_sources[cls.SOURCE_TYPE])
                        for cls in self._api_classes
                    )
                    next_check_str = (
                        next_check.strftime("%H:%M") if next_check else "soon"
                    )
                    _LOGGER.debug(
                        f"All {len(self._api_classes)} API source(s) temporarily disabled due to recent failures. "
                        f"Next retry: {next_check_str}"
                    )
                    self._consecutive_failures += 1
                    error_msg = ErrorDetails.get_message(
                        Errors.ALL_SOURCES_DISABLED,
                        count=len(self._api_classes),
                        next_check=next_check_str,
                    )
                    # Try cache - this is a temporary situation
                    cached_data = self._cache_manager.get_data(
                        area=self.area, target_date=today_date
                    )
                    if cached_data:
                        _LOGGER.debug(
                            "All sources disabled, using cached data for %s.", self.area
                        )
                        # Return cached data directly - no conversion needed
                        # Note: We can't add error/error_code to IntervalPriceData via replace()
                        # since they're not dataclass fields. We use dynamic attributes instead.
                        from dataclasses import replace

                        result = replace(
                            cached_data,
                            using_cached_data=True,
                            last_updated=dt_util.now().isoformat(),
                        )
                        # Add error info as dynamic attributes to indicate temporary situation
                        setattr(result, "_error", error_msg)
                        setattr(result, "_error_code", Errors.ALL_SOURCES_DISABLED)
                        return result
                    return await self._generate_empty_result(
                        error=error_msg, error_code=Errors.ALL_SOURCES_DISABLED
                    )

            # Fetch with fallback using the new manager
            result = await self._fallback_manager.fetch_with_fallback(
                api_instances=api_instances,
                area=self.area,
                reference_time=now,
                session=session,
            )

            # --- DEBUG LOGGING START ---
            if result:
                _LOGGER.debug(
                    f"[{self.area}] Result from FallbackManager: Keys={list(result.keys())}, ErrorKeyPresent={result.get('error') is not None}"
                )
                # Log the raw data content if small enough or relevant parts
                raw_content_preview = str(
                    result.get("xml_responses") or result.get("dict_response")
                )[
                    :200
                ]  # Check both possible raw data keys
                _LOGGER.debug(
                    f"[{self.area}] Raw data preview: {raw_content_preview}..."
                )
            else:
                _LOGGER.debug(
                    f"[{self.area}] Result from FallbackManager is None or empty."
                )
            # --- DEBUG LOGGING END ---

            # Check if FallbackManager returned a result dictionary AND it doesn't contain the 'error' key added by FallbackManager on total failure.
            if isinstance(result, dict) and "error" not in result:
                _LOGGER.debug(
                    f"[{self.area}] Successfully received raw data structure from FallbackManager. Source: {result.get('data_source', 'unknown')}"
                )

                # Process the raw result (this is where parsing happens)
                processed_data = await self._process_result(result)

                # Check data completeness with interval count validation
                from ..const.time import TimeInterval
                from ..timezone.dst_handler import DSTHandler

                today_prices = (
                    processed_data.today_interval_prices if processed_data else {}
                )
                tomorrow_prices = (
                    processed_data.tomorrow_interval_prices if processed_data else {}
                )

                today_count = len(today_prices)
                tomorrow_count = len(tomorrow_prices)

                # Check if we have data (non-empty dictionaries)
                has_today = bool(today_prices)
                has_tomorrow = bool(tomorrow_prices)

                # Use DST-aware interval counting
                expected_today = TimeInterval.get_expected_intervals_for_date(
                    now, self._tz_service.target_timezone
                )
                tomorrow = now + timedelta(days=1)
                # Reconvert to timezone to update DST offset after timedelta
                # Only reconvert if target_timezone is a real timezone object (not a Mock)
                if hasattr(self._tz_service.target_timezone, "tzname"):
                    tomorrow = tomorrow.astimezone(self._tz_service.target_timezone)
                expected_tomorrow = TimeInterval.get_expected_intervals_for_date(
                    tomorrow, self._tz_service.target_timezone
                )

                # Check for DST transitions for logging. Interval counts are
                # config-driven (TimeInterval), never hardcoded.
                normal_intervals = TimeInterval.get_intervals_per_day()
                spring_intervals = TimeInterval.get_intervals_per_day_dst_spring()
                fall_intervals = TimeInterval.get_intervals_per_day_dst_fall()

                is_today_dst = expected_today != normal_intervals
                is_tomorrow_dst = expected_tomorrow != normal_intervals
                today_dst_type = (
                    DSTTransitionType.SPRING_FORWARD
                    if expected_today == spring_intervals
                    else (
                        DSTTransitionType.FALL_BACK
                        if expected_today == fall_intervals
                        else "normal"
                    )
                )
                tomorrow_dst_type = (
                    DSTTransitionType.SPRING_FORWARD
                    if expected_tomorrow == spring_intervals
                    else (
                        DSTTransitionType.FALL_BACK
                        if expected_tomorrow == fall_intervals
                        else "normal"
                    )
                )

                # Check if the data is complete (correct number of intervals)
                # Allow only 1 missing interval for edge cases (API timing, rounding)
                # Stricter validation to catch incomplete data like 94/96
                min_acceptable_today = max(
                    expected_today - 1, 90
                )  # Never accept less than 90
                min_acceptable_tomorrow = max(expected_tomorrow - 1, 90)

                today_complete = (
                    today_count >= min_acceptable_today if has_today else False
                )
                tomorrow_complete = (
                    tomorrow_count >= min_acceptable_tomorrow if has_tomorrow else False
                )

                # Log interval counts for debugging
                if has_today or has_tomorrow:
                    dst_info = []
                    if is_today_dst:
                        dst_info.append(f"today={today_dst_type}")
                    if is_tomorrow_dst:
                        dst_info.append(f"tomorrow={tomorrow_dst_type}")
                    dst_str = f" (DST: {', '.join(dst_info)})" if dst_info else ""

                    _LOGGER.debug(
                        f"[{self.area}] Interval counts: today={today_count}/{expected_today}, "
                        f"tomorrow={tomorrow_count}/{expected_tomorrow}, "
                        f"min_acceptable=(today>={min_acceptable_today}, tomorrow>={min_acceptable_tomorrow}){dst_str}"
                    )

                # Determine if tomorrow data is expected yet
                # Tomorrow data is typically published around 13:00 CET
                # Before that time, we should accept today-only data as complete
                current_hour = now.hour
                tomorrow_window_start = Network.Defaults.SPECIAL_HOUR_WINDOWS[1][
                    0
                ]  # 13:00
                tomorrow_expected = (
                    current_hour >= tomorrow_window_start
                )  # After 13:00, we expect tomorrow data

                # Data is complete if:
                # - We have both today AND tomorrow (always acceptable)
                # - OR we have today complete and tomorrow isn't expected yet (before 13:00)
                rolling_source = result.get("data_source") in Source.ROLLING_SOURCES
                has_complete_data = (
                    has_today
                    if rolling_source
                    else today_complete and (tomorrow_complete or not tomorrow_expected)
                )
                has_partial_data = (has_today or has_tomorrow) and not has_complete_data
                has_any_data = has_today or has_tomorrow

                # Keep coverage details available for diagnosing partial forecasts.
                if has_today and not today_complete:
                    dst_note = (
                        f" (DST {today_dst_type} expects {expected_today})"
                        if is_today_dst
                        else ""
                    )
                    _LOGGER.debug(
                        f"[{self.area}] Incomplete today data from {result.get('data_source', 'unknown')}: "
                        f"{today_count}/{expected_today} intervals (missing {expected_today - today_count}){dst_note}"
                    )
                if has_tomorrow and not tomorrow_complete:
                    dst_note = (
                        f" (DST {tomorrow_dst_type} expects {expected_tomorrow})"
                        if is_tomorrow_dst
                        else ""
                    )
                    if current_hour >= 14:
                        _LOGGER.debug(
                            f"[{self.area}] Incomplete tomorrow data from {result.get('data_source', 'unknown')}: "
                            f"{tomorrow_count}/{expected_tomorrow} intervals (missing {expected_tomorrow - tomorrow_count}){dst_note}"
                        )
                    else:
                        _LOGGER.debug(
                            f"[{self.area}] Tomorrow data not yet available (before 14:00): "
                            f"{tomorrow_count}/{expected_tomorrow} intervals{dst_note}"
                        )

                # Get remaining sources for potential retry
                attempted_so_far = (
                    result.get(
                        "attempted_sources", [result.get("data_source", "unknown")]
                    )
                    if result
                    else []
                )
                configured_sources = [
                    getattr(api, "source_type", type(api).__name__)
                    for api in api_instances
                ]
                remaining_sources = [
                    s for s in configured_sources if s not in attempted_so_far
                ]

                # Case 1: Complete data (both today AND tomorrow) - accept and return
                if (
                    processed_data
                    and has_complete_data
                    and not getattr(processed_data, "_error", None)
                ):
                    _LOGGER.debug(
                        f"[{self.area}] Complete data from {result.get('data_source', 'unknown')}. "
                        f"Today: {len(processed_data.today_interval_prices)}, "
                        f"Tomorrow: {len(processed_data.tomorrow_interval_prices)}"
                    )
                    self._consecutive_failures = 0
                    self._last_api_fetch = now
                    self._active_source = processed_data.source
                    self._attempted_sources = processed_data.attempted_sources
                    self._fallback_sources = [
                        s for s in self._attempted_sources if s != self._active_source
                    ]
                    self._using_cached_data = False

                    # Track all attempted sources
                    for source_name in self._attempted_sources:
                        self._mark_source_attempted(source_name)

                    # Mark source as working
                    if self._active_source and self._active_source not in (
                        "unknown",
                        "None",
                        None,
                    ):
                        self._failed_sources[self._active_source] = None
                        _LOGGER.debug(
                            f"[{self.area}] Source '{self._active_source}' marked as working"
                        )

                    # Cache the data
                    self._cache_manager.store(
                        data=processed_data,
                        area=self.area,
                        source=processed_data.source,
                        timestamp=now,
                    )
                    return processed_data

                # Case 2 & 3: Partial data handling
                elif (
                    processed_data
                    and has_partial_data
                    and not getattr(processed_data, "_error", None)
                ):
                    missing = "tomorrow" if has_today else "today"

                    if remaining_sources:
                        # Case 2: Partial data with remaining sources - try next source
                        _LOGGER.debug(
                            f"[{self.area}] Partial data from {result.get('data_source', 'unknown')} "
                            f"(missing {missing}: today={len(processed_data.today_interval_prices)}, "
                            f"tomorrow={len(processed_data.tomorrow_interval_prices)}) "
                            f"- trying next source: {', '.join(remaining_sources)}"
                        )
                        # Mark this source as providing partial data (not a failure, but incomplete)
                        self._mark_source_attempted(
                            result.get("data_source", "unknown")
                        )

                        # Store partial data as backup
                        partial_data_backup = processed_data

                        # Try remaining sources ONE AT A TIME until we get complete data
                        _LOGGER.debug(
                            f"[{self.area}] Attempting remaining source(s): {', '.join(remaining_sources)}"
                        )
                        processed_retry = None
                        has_complete_retry = False

                        for remaining_source in remaining_sources:
                            remaining_api_instances = [
                                api
                                for api in api_instances
                                if getattr(api, "source_type", type(api).__name__)
                                == remaining_source
                            ]

                            if not remaining_api_instances:
                                continue

                            _LOGGER.debug(
                                f"[{self.area}] Trying remaining source: {remaining_source}"
                            )

                            # Fetch from this source
                            retry_result = (
                                await self._fallback_manager.fetch_with_fallback(
                                    api_instances=remaining_api_instances,
                                    area=self.area,
                                    reference_time=now,
                                    session=session,
                                )
                            )

                            # Process retry result
                            if (
                                isinstance(retry_result, dict)
                                and "error" not in retry_result
                            ):
                                processed_retry = await self._process_result(
                                    retry_result
                                )
                                has_today_retry = processed_retry and bool(
                                    processed_retry.today_interval_prices
                                )
                                has_tomorrow_retry = processed_retry and bool(
                                    processed_retry.tomorrow_interval_prices
                                )
                                has_complete_retry = (
                                    has_today_retry and has_tomorrow_retry
                                )

                                if has_complete_retry:
                                    # Found complete data! Stop trying more sources
                                    _LOGGER.debug(
                                        f"[{self.area}] Source '{remaining_source}' provided complete data - stopping search"
                                    )
                                    break
                                else:
                                    # This source also has partial data - try next if today's data preferred
                                    if has_today_retry and not has_today:
                                        # This source has today's data which we're missing - use it
                                        _LOGGER.debug(
                                            f"[{self.area}] Source '{remaining_source}' has today's data - using it"
                                        )
                                        break
                                    else:
                                        _LOGGER.debug(
                                            f"[{self.area}] Source '{remaining_source}' also has partial data - continuing search"
                                        )
                            else:
                                _LOGGER.debug(
                                    f"[{self.area}] Source '{remaining_source}' failed - continuing search"
                                )

                        # Now check what we got from the remaining sources
                        has_any_retry = processed_retry and (
                            bool(processed_retry.today_interval_prices)
                            or bool(processed_retry.tomorrow_interval_prices)
                        )

                        if (
                            processed_retry
                            and has_any_retry
                            and not getattr(processed_retry, "_error", None)
                        ):
                            # Get retry data details
                            has_today_retry = bool(
                                processed_retry.today_interval_prices
                            )
                            has_tomorrow_retry = bool(
                                processed_retry.tomorrow_interval_prices
                            )
                            has_complete_retry = has_today_retry and has_tomorrow_retry

                            # Only accept retry if it's COMPLETE data
                            if has_complete_retry:
                                # Retry source provided complete data!
                                _LOGGER.debug(
                                    f"[{self.area}] Fallback source provided complete data"
                                )
                                self._consecutive_failures = 0
                                self._last_api_fetch = now
                                self._active_source = processed_retry.source
                                self._attempted_sources = (
                                    attempted_so_far + processed_retry.attempted_sources
                                )
                                self._fallback_sources = [
                                    s
                                    for s in self._attempted_sources
                                    if s != self._active_source
                                ]
                                self._using_cached_data = False

                                # Track all attempted sources
                                for source_name in self._attempted_sources:
                                    self._mark_source_attempted(source_name)

                                # Mark successful source as working
                                if self._active_source and self._active_source not in (
                                    "unknown",
                                    "None",
                                    None,
                                ):
                                    self._failed_sources[self._active_source] = None
                                    _LOGGER.debug(
                                        f"[{self.area}] Source '{self._active_source}' marked as working"
                                    )

                                # Cache the data
                                self._cache_manager.store(
                                    data=processed_retry,
                                    area=self.area,
                                    source=self._active_source,
                                    timestamp=now,
                                )
                                return processed_retry
                            else:
                                # Retry also provided partial data - prefer TODAY's data over tomorrow's
                                has_today_backup = bool(
                                    partial_data_backup.today_interval_prices
                                )

                                if has_today_retry:
                                    # Retry has today's data - prefer it (today is more important)
                                    _LOGGER.debug(
                                        f"[{self.area}] Fallback source provided partial data with today's prices - using it"
                                    )
                                    self._consecutive_failures = 0
                                    self._last_api_fetch = now
                                    self._active_source = processed_retry.source
                                    self._attempted_sources = (
                                        attempted_so_far
                                        + processed_retry.attempted_sources
                                    )
                                    self._fallback_sources = [
                                        s
                                        for s in self._attempted_sources
                                        if s != self._active_source
                                    ]
                                    self._using_cached_data = False

                                    # Track all attempted sources
                                    for source_name in self._attempted_sources:
                                        self._mark_source_attempted(source_name)

                                    # Mark successful source as working
                                    if (
                                        self._active_source
                                        and self._active_source
                                        not in (
                                            "unknown",
                                            "None",
                                            None,
                                        )
                                    ):
                                        self._failed_sources[self._active_source] = None
                                        _LOGGER.debug(
                                            f"[{self.area}] Source '{self._active_source}' marked as working"
                                        )

                                    # Cache the data
                                    self._cache_manager.store(
                                        data=processed_retry,
                                        area=self.area,
                                        source=self._active_source,
                                        timestamp=now,
                                    )
                                    return processed_retry
                                elif has_today_backup:
                                    # Backup has today's data, retry only has tomorrow - use backup
                                    _LOGGER.debug(
                                        f"[{self.area}] Fallback only has tomorrow, using backup with today's prices"
                                    )
                                    attempted_so_far = (
                                        attempted_so_far
                                        + processed_retry.attempted_sources
                                    )
                                else:
                                    # Both only have tomorrow - use first partial (backup)
                                    _LOGGER.debug(
                                        f"[{self.area}] Both sources only have tomorrow, using first partial as backup"
                                    )
                                    attempted_so_far = (
                                        attempted_so_far
                                        + processed_retry.attempted_sources
                                    )
                        else:
                            # All remaining sources failed or had errors
                            _LOGGER.debug(
                                f"[{self.area}] All remaining sources failed or returned invalid data"
                            )

                        # If all remaining sources failed, use the partial data backup
                        _LOGGER.debug(
                            f"[{self.area}] All remaining sources failed, using partial data from {result.get('data_source', 'unknown')}"
                        )
                        self._consecutive_failures = 0
                        self._last_api_fetch = now
                        self._active_source = partial_data_backup.source
                        self._attempted_sources = list(set(attempted_so_far))
                        self._fallback_sources = [
                            s
                            for s in self._attempted_sources
                            if s != self._active_source
                        ]

                        # Track sources
                        for source_name in self._attempted_sources:
                            self._mark_source_attempted(source_name)

                        # Cache partial data
                        self._cache_manager.store(
                            data=partial_data_backup,
                            area=self.area,
                            source=self._active_source,
                            timestamp=now,
                        )
                        return partial_data_backup

                    else:
                        # Case 3: No remaining sources, accept partial data
                        _LOGGER.debug(
                            f"[{self.area}] Accepting partial data from {result.get('data_source', 'unknown')} "
                            f"(missing {missing}, no remaining sources). "
                            f"Today: {len(processed_data.today_interval_prices)}, "
                            f"Tomorrow: {len(processed_data.tomorrow_interval_prices)}"
                        )
                        self._consecutive_failures = 0
                        self._last_api_fetch = now
                        self._active_source = processed_data.source
                        self._attempted_sources = processed_data.attempted_sources
                        self._fallback_sources = [
                            s
                            for s in self._attempted_sources
                            if s != self._active_source
                        ]
                        self._using_cached_data = False

                        # Track attempted sources
                        for source_name in self._attempted_sources:
                            self._mark_source_attempted(source_name)

                        # Mark source as working (even though incomplete)
                        if self._active_source and self._active_source not in (
                            "unknown",
                            "None",
                            None,
                        ):
                            self._failed_sources[self._active_source] = None

                        # Cache the partial data
                        self._cache_manager.store(
                            data=processed_data,
                            area=self.area,
                            source=processed_data.source,
                            timestamp=now,
                        )
                        return processed_data

                # Case 4: Validation/processing failed - try remaining sources
                else:
                    # Processing/validation failed
                    failed_source = result.get("data_source", "unknown")
                    error_info = (
                        getattr(
                            processed_data,
                            "_error",
                            "Processing failed to produce valid data",
                        )
                        if processed_data
                        else "Processing returned None or empty"
                    )
                    _LOGGER.debug(
                        f"[{self.area}] {failed_source}: Fetch succeeded but validation failed ({error_info}) - trying next source"
                    )

                    # Mark this source as failed (with current timestamp)
                    if failed_source and failed_source not in ("unknown", "None", None):
                        self._failed_sources[failed_source] = now
                        self._mark_source_attempted(failed_source)

                    if remaining_sources:
                        # Try remaining sources
                        _LOGGER.debug(
                            f"[{self.area}] Attempting remaining source(s): {', '.join(remaining_sources)}"
                        )
                        remaining_api_instances = [
                            api
                            for api in api_instances
                            if getattr(api, "source_type", type(api).__name__)
                            in remaining_sources
                        ]

                        # Fetch from remaining sources
                        retry_result = await self._fallback_manager.fetch_with_fallback(
                            api_instances=remaining_api_instances,
                            area=self.area,
                            reference_time=now,
                            session=session,
                        )

                        # Process retry result
                        if (
                            isinstance(retry_result, dict)
                            and "error" not in retry_result
                        ):
                            processed_retry = await self._process_result(retry_result)
                            has_today_retry = processed_retry and bool(
                                processed_retry.today_interval_prices
                            )
                            has_tomorrow_retry = processed_retry and bool(
                                processed_retry.tomorrow_interval_prices
                            )
                            has_complete_retry = has_today_retry and has_tomorrow_retry
                            has_any_retry = has_today_retry or has_tomorrow_retry

                            if (
                                processed_retry
                                and has_any_retry
                                and not getattr(processed_retry, "_error", None)
                            ):
                                # Retry source succeeded!
                                success_type = (
                                    "complete" if has_complete_retry else "partial"
                                )
                                _LOGGER.debug(
                                    f"[{self.area}] Fallback source provided {success_type} data"
                                )
                                self._consecutive_failures = 0
                                self._last_api_fetch = now
                                self._active_source = processed_retry.source
                                self._attempted_sources = (
                                    attempted_so_far
                                    + retry_result.get("attempted_sources", [])
                                )
                                self._fallback_sources = [
                                    s
                                    for s in self._attempted_sources
                                    if s != self._active_source
                                ]
                                self._using_cached_data = False

                                # Track all attempted sources
                                for source_name in self._attempted_sources:
                                    self._mark_source_attempted(source_name)

                                # Mark successful source as working
                                if self._active_source and self._active_source not in (
                                    "unknown",
                                    "None",
                                    None,
                                ):
                                    self._failed_sources[self._active_source] = None
                                    _LOGGER.debug(
                                        f"[{self.area}] Source '{self._active_source}' marked as working"
                                    )

                                # Cache the data
                                self._cache_manager.store(
                                    data=processed_retry,
                                    area=self.area,
                                    source=self._active_source,
                                    timestamp=now,
                                )
                                return processed_retry
                            else:
                                # Retry validation also failed
                                _LOGGER.debug(
                                    f"[{self.area}] Retry source '{retry_result.get('data_source', 'unknown')}' also failed validation"
                                )
                                attempted_so_far.extend(
                                    retry_result.get("attempted_sources", [])
                                )

                    # If retry also failed or no remaining sources, fall through to cache handling
                    # Update attempted_sources to include retry attempts
                    if (
                        "retry_result" in locals()
                        and retry_result
                        and isinstance(retry_result, dict)
                    ):
                        result["attempted_sources"] = list(set(attempted_so_far))
                    _LOGGER.debug(
                        f"[{self.area}] All sources failed fetch or validation. Error: {error_info}"
                    )

            # Handle fetch failure (result is None or the error dict from FallbackManager) OR processing failure
            error_info = "Unknown fetch/processing error"  # Default error
            if (
                result
                and "error" in result
                and isinstance(result.get("error"), Exception)
            ):  # Check if error key exists and is an Exception
                error_info = str(
                    result.get("error", "Unknown fetch error")
                )  # Error from FallbackManager
            elif not result:
                error_info = "No result from FallbackManager"
            # If processing failed, error_info might have been set in the 'else' block above

            # Changed to DEBUG - specific errors already logged by parser/processor
            _LOGGER.debug(
                f"Failed to get valid processed data for area {self.area}. Error: {error_info}"
            )
            self._consecutive_failures += 1
            self._attempted_sources = (
                result.get("attempted_sources", []) if result else []
            )
            self._active_source = "None"
            self._fallback_sources = (
                self._attempted_sources
            )  # All attempted sources failed or processing failed

            # Track all attempted sources in comprehensive list
            for source_name in self._attempted_sources:
                self._mark_source_attempted(source_name)

            # Mark attempted sources as failed
            if self._attempted_sources:
                # Calculate when sources will be retried
                next_check = self._source_retry_at(now)
                next_check_str = next_check.strftime("%H:%M") if next_check else "soon"

                _LOGGER.debug(
                    f"[{self.area}] All attempted sources failed. "
                    f"Failed source(s): {', '.join(self._attempted_sources)}. "
                    f"Sources become eligible for retry at {next_check_str}."
                )

                for source_name in self._attempted_sources:
                    # Mark source as failed with current timestamp
                    self._failed_sources[source_name] = now

                # Schedule health check task (once) if not already running
                if not self._health_check_scheduled:
                    # Set flag BEFORE creating the task so concurrent failure
                    # paths in the same area cannot double-schedule.
                    self._health_check_scheduled = True
                    _LOGGER.debug(
                        f"[{self.area}] Scheduling daily health check task "
                        f"(will validate all {len(self._api_classes)} sources during windows at "
                        f"{', '.join([f'{start:02d}:00-{end:02d}:00' for start, end in Network.Defaults.SPECIAL_HOUR_WINDOWS])})"
                    )
                    self._health_check_task = asyncio.create_task(
                        self._schedule_health_check()
                    )

            # Try to use cached data as a last resort - specify today's date
            cached_data = self._cache_manager.get_data(
                area=self.area, target_date=today_date  # Specify today
            )
            if cached_data:
                _LOGGER.debug(
                    "Using cached data for %s due to fetch/processing failure.",
                    self.area,
                )
                self._using_cached_data = True
                # Return cached data directly - no conversion needed
                from dataclasses import replace

                return replace(
                    cached_data,
                    using_cached_data=True,
                    last_updated=dt_util.now().isoformat(),
                )
            else:
                # Format the list of attempted sources for user-friendly error message
                attempted_sources_str = (
                    ", ".join(self._attempted_sources)
                    if self._attempted_sources
                    else "unknown"
                )
                _LOGGER.debug(
                    "Attempted sources failed for %s and no usable cache available for today (%s). "
                    "Attempted sources: %s",
                    self.area,
                    today_date,
                    attempted_sources_str,
                )
                self._using_cached_data = (
                    True  # Indicate we intended to use cache but failed
                )
                # Generate empty result if fetch and cache fail
                return await self._generate_empty_result(
                    error=f"Fetch/Processing failed: {error_info}",
                    error_code=Errors.API_ERROR,
                )

        except Exception as e:
            _LOGGER.error(
                f"Unexpected error during fetch_data for area {self.area}: {e}",
                exc_info=True,
            )
            self._consecutive_failures += 1

            # Ensure exchange service is initialized even on error path for _generate_empty_result
            await self._ensure_exchange_service()

            # Try cache on unexpected error - specify today's date
            cached_data = self._cache_manager.get_data(
                area=self.area, target_date=today_date  # Specify today
            )
            if cached_data:
                _LOGGER.warning(
                    "Using cached data for %s due to unexpected error: %s", self.area, e
                )
                self._using_cached_data = True
                # Return cached data directly - no conversion needed
                from dataclasses import replace

                return replace(
                    cached_data,
                    using_cached_data=True,
                    last_updated=dt_util.now().isoformat(),
                )
            else:
                # Generate empty result if no cache
                return await self._generate_empty_result(
                    error=f"Unexpected error: {str(e)}", error_code=Errors.API_ERROR
                )

    async def _process_result(
        self, result: Dict[str, Any], is_cached: bool = False
    ) -> Dict[str, Any]:
        """Process raw result data (either fresh or cached).

        Args:
            result: Raw result data from fetch or cache.
            is_cached: Flag indicating if the data came from cache.

        Returns:
            Processed data dictionary.
        """
        # Ensure exchange service is initialized before processing
        await self._ensure_exchange_service()

        # Basic validation
        if not result or not isinstance(result, dict):
            _LOGGER.error(f"Invalid result provided for processing area {self.area}")
            return await self._generate_empty_result(
                error="Invalid data structure for processing",
                error_code=Errors.INVALID_DATA,
            )

        # Add/update metadata before processing
        result["area"] = self.area
        result["target_currency"] = self.currency
        # Set using_cached_data based on the flag passed, not just the input dict
        result["using_cached_data"] = is_cached
        result["vat_rate"] = self.vat_rate * 100
        result["include_vat"] = self.include_vat
        result["display_unit"] = self.display_unit

        # Use data processor to generate final result
        try:
            processed_price_data = await self._data_processor.process(result)

            # Check if processor returned None (validation failure)
            if processed_price_data is None:
                _LOGGER.debug(
                    f"[{self.area}] Data processor returned None (validation failure)"
                )
                return await self._generate_empty_result(
                    error="Validation failed - processor returned None",
                    error_code=Errors.INVALID_DATA,
                )

            # If processing resulted in empty prices, mark as error
            # This prevents empty data from being accepted as valid
            if (
                not processed_price_data.today_interval_prices
                and not processed_price_data.tomorrow_interval_prices
            ):
                _LOGGER.debug(
                    f"[{self.area}] Data processor returned empty prices - returning empty result"
                )
                return await self._generate_empty_result(
                    error="Processing failed - no price data available",
                    error_code=Errors.INVALID_DATA,
                )

            # Add runtime metadata directly to IntervalPriceData
            processed_price_data.last_updated = dt_util.now().isoformat()

            # Add metadata that's not available during processing
            processed_price_data.attempted_sources = result.get("attempted_sources", [])
            processed_price_data.using_cached_data = is_cached

            # Store validated/failed sources for diagnostics (these are manager-specific).
            # _failed_sources is typed Dict[str, Any] on IntervalPriceData and is
            # serialized via to_cache_dict(); keep it keyed by source name so the
            # round-trip stays well-formed.
            processed_price_data._validated_sources = self.get_validated_sources()
            failed_source_details = self.get_failed_source_details()
            if failed_source_details:
                processed_price_data._failed_sources = {
                    entry["source"]: entry for entry in failed_source_details
                }

            # Return IntervalPriceData directly - sensors will access properties
            return processed_price_data
        except Exception as proc_err:
            _LOGGER.error(
                f"Error processing data for area {self.area}: {proc_err}", exc_info=True
            )
            return await self._generate_empty_result(
                error=f"Processing error: {proc_err}", error_code=Errors.API_ERROR
            )

    async def _generate_empty_result(
        self, error: Optional[str] = None, error_code: Optional[str] = None
    ) -> "IntervalPriceData":
        """Generate an empty result when data is unavailable.

        Args:
            error: Human-readable error message
            error_code: Machine-readable error code for programmatic handling

        Returns:
            Empty IntervalPriceData instance with error information.
        """
        from .data_models import IntervalPriceData

        # Ensure exchange service is initialized before processing empty result
        await self._ensure_exchange_service()

        now = dt_util.now()

        # Create empty IntervalPriceData with error information
        empty_data = IntervalPriceData(
            source="None",
            area=self.area,
            source_currency=self.currency,
            target_currency=self.currency,
            today_interval_prices={},
            tomorrow_interval_prices={},
            source_timezone=None,
            target_timezone=(
                str(self._tz_service.target_timezone) if self._tz_service else "UTC"
            ),
            attempted_sources=self._attempted_sources,
            fallback_sources=self._fallback_sources,
            using_cached_data=self._using_cached_data
            or (error == "Rate limited, no cache available"),
            last_updated=now.isoformat(),
            vat_rate=self.vat_rate,
            vat_included=self.include_vat,
            display_unit=self.display_unit,
            _tz_service=self._tz_service,
        )

        # Add error tracking as dynamic attributes (not stored in cache)
        empty_data._error = (
            error or f"Failed to fetch data after {self._consecutive_failures} attempts"
        )
        empty_data._error_code = error_code
        empty_data._consecutive_failures = self._consecutive_failures
        empty_data._all_attempted_sources = self._all_attempted_sources
        empty_data._validated_sources = self.get_validated_sources()

        return empty_data

    def get_cached_data(self) -> Optional[IntervalPriceData]:
        """Return today's cached prices without contacting any provider.

        Reading today's cache moves yesterday's tomorrow prices to today just
        after midnight, so the result describes the current display day. None
        if there is no such cache or the price config changed since it was
        computed.
        """
        now = dt_util.now()
        cached = self._cache_manager.get_data(
            area=self.area, target_date=self._today_in_target_tz(now)
        )
        if cached is None or self._price_config_changed(cached):
            return None
        from dataclasses import replace

        return replace(cached, using_cached_data=True, last_updated=now.isoformat())

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get statistics about the data cache.

        Returns:
            Cache statistics from CacheManager.
        """
        # Delegate to CacheManager
        return self._cache_manager.get_cache_stats()

    async def clear_cache(self, target_date: Optional[date] = None):
        """Clear the price cache and immediately fetch fresh data."""
        # Clear the cache first (synchronous operation)
        cleared = self._cache_manager.clear_cache(target_date=target_date)
        if cleared:
            _LOGGER.info(
                "Cache cleared for all areas. Forcing fresh fetch for area %s.",
                self.area,
            )
            # Force a new fetch - this will return fresh data
            # fetch_data returns IntervalPriceData, not a dict
            fresh_data = await self.fetch_data(force=True)
            has_data = bool(fresh_data and fresh_data.today_interval_prices)
            _LOGGER.debug(f"Fresh data fetched after cache clear: has_data={has_data}")

            # Schedule health check to validate all sources after manual cache clear
            # Cancel existing health check task if running
            if self._health_check_task and not self._health_check_task.done():
                _LOGGER.debug(
                    f"[{self.area}] Cancelling existing health check task before creating new one"
                )
                self._health_check_task.cancel()
                try:
                    await self._health_check_task
                except asyncio.CancelledError:
                    pass

            self._health_check_task = asyncio.create_task(
                self._schedule_health_check(run_immediately=True)
            )
            _LOGGER.info(f"[{self.area}] Scheduled health check after cache clear")

            return fresh_data
        return None

    async def async_close(self):
        """Close any open sessions and resources."""
        # Cancel health check task if running
        if self._health_check_task and not self._health_check_task.done():
            _LOGGER.debug(f"[{self.area}] Cancelling health check task during shutdown")
            self._health_check_task.cancel()
            try:
                await self._health_check_task
            except asyncio.CancelledError:
                pass

        # Close the exchange service session if it was initialized
        if self._exchange_service:
            await self._exchange_service.close()
        # Note: aiohttp session passed to APIs is managed by HA and shouldn't be closed here.


# --- Coordinator Class ---


class UnifiedPriceCoordinator(DataUpdateCoordinator):
    """Data update coordinator using the unified price manager."""

    def __init__(
        self,
        hass: HomeAssistant,
        area: str,
        currency: str,
        update_interval: timedelta,
        config: Dict[str, Any],
    ):
        """Initialize the coordinator.

        Args:
            hass: Home Assistant instance
            area: Area code
            currency: Currency code
            update_interval: Update interval
            config: Configuration dictionary
        """
        # Ensure minimum update interval from constants is respected
        min_interval_seconds = (
            Defaults.UPDATE_INTERVAL * Network.Defaults.SECONDS_PER_MINUTE
        )  # Default interval in minutes
        effective_interval_seconds = max(
            update_interval.total_seconds(), min_interval_seconds
        )
        effective_update_interval = timedelta(seconds=effective_interval_seconds)

        if update_interval.total_seconds() < min_interval_seconds:
            _LOGGER.warning(
                "Configured update interval (%s s) is less than the minimum allowed (%s s). Using minimum interval.",
                update_interval.total_seconds(),
                min_interval_seconds,
            )

        super().__init__(
            hass,
            _LOGGER,
            name=f"gespot_{area}",  # Removed backslash
            update_interval=effective_update_interval,  # Use effective interval
        )

        self.area = area
        self.currency = currency
        self.config = config
        self._update_failure_logged = False
        self._unavailable_updates = 0
        self._unavailable_since: Optional[datetime] = None
        self._unsub_interval_update: Optional[CALLBACK_TYPE] = None
        # Spread areas over one refresh period: a 14-sensor area takes about
        # 0.1 s to recompute, so many areas at once would stall the event loop.
        # Stay within one price interval so every interval start is written.
        self._interval_update_offset = random.uniform(
            0,
            min(
                effective_update_interval.total_seconds(),
                TimeInterval.get_interval_seconds(),
            ),
        )

        # Create unified price manager
        self.price_manager = UnifiedPriceManager(
            hass=hass, area=area, currency=currency, config=config
        )

    async def _async_setup(self) -> None:
        """Start writing cached prices at every interval start."""
        await super()._async_setup()
        self._schedule_interval_update()

    @callback
    def _schedule_interval_update(self) -> None:
        """Schedule the next interval-start state write in the display timezone."""
        interval = TimeInterval.get_interval_seconds()
        # Count from the interval start just written, not the delayed write.
        now = dt_util.utcnow() - timedelta(seconds=self._interval_update_offset)
        offset = now.astimezone(
            self.price_manager._tz_service.target_timezone
        ).utcoffset()
        local = now.timestamp() + offset.total_seconds()
        start = (local // interval + 1) * interval - offset.total_seconds()
        self._unsub_interval_update = async_track_point_in_utc_time(
            self.hass,
            self._async_handle_interval_start,
            dt_util.utc_from_timestamp(start + self._interval_update_offset),
        )

    @callback
    def _async_handle_interval_start(self, now: datetime) -> None:
        """Show the new interval's cached price without waiting for a refresh.

        Listeners are otherwise notified only when a refresh returns, and a
        refresh can wait more than a minute on slow or failing providers. A new
        day is the exception: the current data describes the previous day, so
        show today's cache (reading it moves tomorrow's prices to today) and
        refresh. The refresh may wait on providers for the next day's prices.
        """
        self._schedule_interval_update()
        if self.data is None:
            return
        display_tz = self.price_manager._tz_service.target_timezone
        start = now - timedelta(seconds=self._interval_update_offset)
        previous = start - timedelta(seconds=TimeInterval.get_interval_seconds())
        if (
            start.astimezone(display_tz).date()
            != previous.astimezone(display_tz).date()
        ):
            cached = self.price_manager.get_cached_data()
            if cached is not None and cached.current_price is not None:
                self.async_set_updated_data(cached)
            self.config_entry.async_create_background_task(
                self.hass, self.async_refresh(), f"{self.name} new day refresh"
            )
            return
        self.async_update_listeners()

    async def async_shutdown(self) -> None:
        """Cancel interval-start writes as well as scheduled refreshes."""
        if self._unsub_interval_update:
            self._unsub_interval_update()
            self._unsub_interval_update = None
        await super().async_shutdown()

    async def _async_update_data(self):
        """Fetch data from price manager.

        Returns:
            IntervalPriceData instance with price data and computed properties
        """
        try:
            # Fetch data using the manager's logic (includes rate limiting, fallback, caching)
            data = await self.price_manager.fetch_data()
            if (
                not hasattr(data, "today_interval_prices")
                or (
                    not data.today_interval_prices and not data.tomorrow_interval_prices
                )
                or getattr(data, "current_price", None) is None
            ):
                self._unavailable_updates += 1
                now = dt_util.utcnow()
                if self._unavailable_since is None:
                    self._unavailable_since = now
                # Log specific error if available
                error_msg = (
                    getattr(data, "_error", None)
                    or "No current interval price available"
                )

                if self.price_manager.is_in_grace_period():
                    _LOGGER.debug(
                        "Update pending for area %s: %s (startup grace period)",
                        self.area,
                        error_msg,
                    )
                elif not self._update_failure_logged and (
                    getattr(data, "_error_code", None) == Errors.NO_SOURCES_CONFIGURED
                    or (
                        max(
                            self._unavailable_updates,
                            getattr(data, "_consecutive_failures", 0),
                        )
                        >= Network.Defaults.RETRY_COUNT
                        and now - self._unavailable_since
                        >= timedelta(
                            minutes=Network.Defaults.MIN_UPDATE_INTERVAL_MINUTES
                        )
                    )
                ):
                    _LOGGER.warning(
                        "Update failed for area %s: %s", self.area, error_msg
                    )
                    self._update_failure_logged = True
                else:
                    _LOGGER.debug(
                        "Update still failing for area %s: %s", self.area, error_msg
                    )

                return data
            self._unavailable_updates = 0
            self._unavailable_since = None
            if self._update_failure_logged:
                _LOGGER.info("Price data recovered for area %s", self.area)
                self._update_failure_logged = False
            return data
        except Exception as e:
            _LOGGER.error(
                "Unexpected error during coordinator update for area %s: %s",
                self.area,
                e,
                exc_info=True,
            )
            # Return last known good data if available
            if self.data:
                _LOGGER.warning(
                    "Returning last known data for %s due to update error.", self.area
                )
                return self.data
            else:
                # If no previous data, return empty IntervalPriceData
                try:
                    return await self.price_manager._generate_empty_result(
                        error=f"Coordinator update error: {e}",
                        error_code=Errors.API_ERROR,
                    )
                except Exception as gen_err:
                    _LOGGER.error(
                        "Failed to generate empty result during coordinator error handling: %s",
                        gen_err,
                    )
                    # Return a minimal IntervalPriceData if empty result generation fails
                    from .data_models import IntervalPriceData

                    minimal_data = IntervalPriceData(
                        area=self.area,
                        source="None",
                    )
                    minimal_data._error = f"Coordinator update error and failed to generate empty result: {e}"
                    return minimal_data

    async def force_update(self):
        """Force an update regardless of schedule and rate limits."""
        _LOGGER.info(f"Forcing update for area {self.area}")
        # Call manager's fetch with force=True
        await self.price_manager.fetch_data(force=True)
        # Trigger HA state update
        await self.async_request_refresh()
        _LOGGER.debug(f"Force update complete for area {self.area}")

    async def clear_cache(self, target_date: Optional[date] = None):
        """Clear the price cache and force immediate refresh with fresh data."""
        # Call the manager's clear_cache which fetches fresh data
        fresh_data = await self.price_manager.clear_cache(target_date=target_date)
        if fresh_data:
            _LOGGER.info("Cache cleared and fresh data fetched for area %s", self.area)
            # Directly update coordinator data with the fresh result
            self.async_set_updated_data(fresh_data)
            return True
        return False

    async def async_close(self):
        """Close any open sessions and resources via the manager."""
        await self.price_manager.async_close()
        _LOGGER.debug("Closed resources for coordinator %s", self.area)
