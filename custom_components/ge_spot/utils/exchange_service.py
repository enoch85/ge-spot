"""Currency exchange rate service for GE-Spot."""

import logging
import xml.etree.ElementTree as ET
import aiohttp
import aiofiles
import datetime
import json
import os
import time
from zoneinfo import ZoneInfo
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from ..const.currencies import Currency
from ..const.network import Network
from ..const.api import ECB
from ..const.attributes import Attributes
from ..api.base.error_handler import retry_with_backoff

_LOGGER = logging.getLogger(__name__)

# Cache file name used when a Home Assistant config path is available. Stored in
# the config directory so it survives container/add-on recreation (e.g. version
# upgrades), unlike the home-directory fallback in _get_default_cache_path.
EXCHANGE_RATE_CACHE_FILENAME = "ge_spot_exchange_rates.json"

ECB_TIMEZONE = ZoneInfo(ECB.TIMEZONE)


def easter_sunday(year: int) -> datetime.date:
    """Return the date of Easter in the Gregorian calendar (Butcher's algorithm)."""
    a, (b, c) = year % 19, divmod(year, 100)
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    month, day = divmod(d + e - 7 * ((a + 11 * d + 22 * e) // 451) + 114, 31)
    return datetime.date(year, month, day + 1)


def last_publication(now: datetime.datetime) -> datetime.datetime:
    """Return when the ECB published its newest rates, by its own calendar.

    Args:
        now: Any time, timezone-aware

    Returns:
        16:00 Frankfurt time on the latest day with new rates
    """
    local = now.astimezone(ECB_TIMEZONE)
    due = local.replace(hour=ECB.PUBLICATION_HOUR, minute=0, second=0, microsecond=0)
    if due > local:
        due -= datetime.timedelta(days=1)
    while (
        due.weekday() >= 5
        or (due.month, due.day) in ECB.CLOSING_DAYS
        or (due.date() - easter_sunday(due.year)).days in (-2, 1)
    ):
        due -= datetime.timedelta(days=1)
    return due


class ExchangeRateFetchError(Exception):
    """Raised when fresh exchange rates cannot be fetched/parsed from ECB."""


class ExchangeRateService:
    """Service to fetch and cache currency exchange rates."""

    def __init__(self, session=None, cache_file=None):
        """Initialize the exchange rate service."""
        self.session = session
        # A session injected by Home Assistant (async_get_clientsession) is
        # shared and managed by HA; we must never close it. Only a session we
        # create ourselves (standalone scripts/tests) is owned and closed by us.
        self._owns_session = session is None
        self.cache_file = cache_file or self._get_default_cache_path()
        self.rates = {}
        self.last_update = 0
        self.rates_day = datetime.date.min  # The ECB's own date of the rates
        self.hass = None
        self._update_listeners = []
        self._handlers_registered = False
        self._loss_logged = False

    def _get_default_cache_path(self):
        """Get default path for cache file."""
        try:
            home_dir = os.path.expanduser("~")
            return os.path.join(home_dir, ".ge_spot_exchange_rates.json")
        except Exception:
            return "/tmp/ge_spot_exchange_rates.json"

    async def _ensure_session(self):
        """Ensure we have an aiohttp session.

        Fallback only for standalone use (scripts/tests) where no Home Assistant
        session was injected. In Home Assistant the shared session from
        async_get_clientsession is passed in via get_exchange_service, which
        also avoids blocking SSL certificate loading on the event loop.
        """
        if self.session is None:
            self.session = aiohttp.ClientSession()
            self._owns_session = True

    async def close(self):
        """Close the session only if we own it.

        A shared Home Assistant session (async_get_clientsession) is managed by
        HA and must not be closed here.
        """
        if self.session and self._owns_session:
            await self.session.close()
            self.session = None

    @retry_with_backoff(max_retries=Network.Defaults.RETRY_COUNT)
    async def _fetch_ecb_rates(self):
        """Fetch exchange rates from the European Central Bank.

        Raises on failure (connection error, non-200 status, or unparseable
        response) instead of returning ``None``. Swallowing the error here would
        defeat the @retry_with_backoff decorator (it only retries on raised
        exceptions, so a returned ``None`` looks like success) and hide the real
        cause from get_rates, so the error is allowed to propagate.
        """
        await self._ensure_session()

        async with self.session.get(
            Network.URLs.ECB, timeout=Network.Defaults.HTTP_TIMEOUT
        ) as response:
            if response.status != 200:
                raise ExchangeRateFetchError(
                    f"Failed to fetch exchange rates: HTTP {response.status}"
                )
            xml_data = await response.text()

        rates = self._parse_ecb_xml(xml_data)
        if not rates:
            raise ExchangeRateFetchError(
                "ECB response could not be parsed into exchange rates"
            )
        return rates

    def _parse_ecb_xml(self, xml_data):
        """Parse ECB exchange rate XML data."""
        try:
            root = ET.fromstring(xml_data)
            ns = {"gesmes": ECB.XML_NAMESPACE_GESMES, "ecb": ECB.XML_NAMESPACE_ECB}

            # ECB always uses EUR as the base currency
            rates = {
                Currency.EUR: 1.0,
                Currency.CENTS: 100.0,
            }  # Add cents with fixed rate to EUR

            # Find exchange rates in the XML
            cubes = root.findall(".//ecb:Cube[@currency]", ns)
            if not cubes:
                return None
            for cube in cubes:
                currency = cube.attrib.get("currency")
                rate = float(cube.attrib.get("rate"))
                rates[currency] = rate

            day = root.find(".//ecb:Cube[@time]", ns).attrib["time"]
            self.rates_day = datetime.date.fromisoformat(day)

            _LOGGER.info("Fetched %d exchange rates", len(rates) - 1)
            return rates
        except Exception as e:
            _LOGGER.debug("Error parsing ECB XML: %s", e)
            return None

    async def _load_cache(self):
        """Load exchange rates from the cache file if present and within max age.

        Uses async file I/O only (aiofiles, which reads on a worker thread) so no
        blocking disk I/O runs on the event loop -- os.path.exists/getmtime would
        each call the blocking os.stat. Outdated rates are ignored (treated as a
        cache miss) so they can never be used for conversion.
        """
        try:
            async with aiofiles.open(self.cache_file, "r") as f:
                content = await f.read()
            data = json.loads(content)
            rates_day = datetime.date.fromisoformat(data.get("rates_day", "0001-01-01"))
        except FileNotFoundError:
            return False
        except Exception as e:
            _LOGGER.error("Error loading exchange rate cache: %s", e)
            return False

        if not data or "rates" not in data:
            return False

        # _save_cache always writes "timestamp"; default to 0 (treated as stale)
        # if a legacy/hand-written file lacks it.
        timestamp = data.get("timestamp", 0)
        age = time.time() - timestamp
        if self._outdated(timestamp, rates_day):
            _LOGGER.debug("Ignoring outdated cached exchange rates (%.1fh)", age / 3600)
            return False

        self.rates = data["rates"]

        # Ensure cents currency is always available
        if Currency.CENTS not in self.rates:
            self.rates[Currency.CENTS] = 100.0

        self.last_update = timestamp
        self.rates_day = rates_day

        _LOGGER.info(
            "Loaded exchange rates from cache (age: %.1fs, currencies: %d)",
            age,
            len(self.rates),
        )
        return True

    async def _save_cache(self):
        """Save exchange rates to cache file asynchronously."""
        if not self.rates:
            return False

        try:
            data = {
                "rates": self.rates,
                "timestamp": time.time(),
                "rates_day": self.rates_day.isoformat(),
                "date": datetime.datetime.now().isoformat(),
            }

            async with aiofiles.open(self.cache_file, "w") as f:
                await f.write(json.dumps(data))

            _LOGGER.debug("Saved exchange rates to %s", self.cache_file)
            return True
        except Exception as e:
            _LOGGER.error("Error saving exchange rate cache: %s", e)
            return False

    async def get_rates(self, force_refresh=False):
        """Get exchange rates, always preferring fresh ECB data.

        Rates are only ever returned when fetched within ECB.RATES_MAX_AGE_SECONDS, or
        when no newer ones were due before that (stale rates risk materially wrong
        prices). Resolution order:
        fresh ECB fetch -> persistent cache within max age. The cache is written
        on every successful fetch, so it acts as a self-updating fallback. If
        nothing qualifies, an empty dict is returned and callers skip conversion
        gracefully. This method never raises, so a transient ECB outage can never
        block setup or price processing.
        """
        now = time.time()

        # Discard in-memory rates that have aged out so they can't be reused.
        if self.rates and not self._rates_fresh():
            _LOGGER.info("Held exchange rates exceeded max age; discarding.")
            self.rates = {}
            self.last_update = 0

        # Fall back to cache only when nothing fresh is in memory. _load_cache
        # itself rejects anything older than the max age.
        if not self.rates:
            await self._load_cache()

        # Fetch fresh rates when forced, or when we still have nothing fresh.
        if force_refresh or not self.rates:
            fresh_rates = None
            try:
                _LOGGER.debug("Attempting to fetch fresh exchange rates from ECB.")
                fresh_rates = (
                    await self._fetch_ecb_rates()
                )  # retries; raises on failure
            except Exception as e:
                _LOGGER.debug("Fetching fresh ECB rates failed after retries: %s", e)

            if fresh_rates:
                _LOGGER.info("Successfully fetched fresh exchange rates.")
                self.rates = fresh_rates
                self.last_update = now
                self._loss_logged = False
                await self._save_cache()

        # Fresh fetch succeeded, or a fresh (<= max age) cache was loaded above.
        if self.rates:
            return self.rates

        # Nothing within the max age: do not risk wrong prices. Leave rates empty
        # so currency conversion is skipped. The persistent cache (written on
        # every successful fetch) and the scheduled handlers recover us as soon
        # as ECB is reachable again.
        _LOGGER.log(
            logging.DEBUG if self._loss_logged else logging.ERROR,
            "No exchange rates within %dh available (ECB unreachable and no "
            "fresh cache). Currency conversion is paused; prices remain in their "
            "source currency until ECB is reachable again.",
            int(ECB.RATES_MAX_AGE_SECONDS // 3600),
        )
        self._loss_logged = True
        self.rates = {}
        self.last_update = 0
        return self.rates

    def _rates_fresh(self):
        """Return True if currently held rates are within the max age."""
        return bool(self.rates) and not self._outdated(self.last_update, self.rates_day)

    @staticmethod
    def _outdated(fetched_at: float, rates_day: datetime.date) -> bool:
        """Return True if rates are past the max age and newer ones were due before."""
        limit = dt_util.utcnow() - datetime.timedelta(seconds=ECB.RATES_MAX_AGE_SECONDS)
        return (
            fetched_at < limit.timestamp()
            and rates_day < last_publication(limit).date()
        )

    async def convert(self, amount, from_currency, to_currency):
        """Convert an amount from one currency to another."""
        if from_currency == to_currency or amount is None:
            return amount

        rates = await self.get_rates()

        # Special handling for cents currency
        if from_currency == Currency.CENTS and to_currency == Currency.USD:
            # Convert from cents to USD (divide by 100)
            result = amount / 100.0
            _LOGGER.debug(
                "Currency conversion: %s %s → %s %s (cents to USD)",
                amount,
                from_currency,
                result,
                to_currency,
            )
            return result

        if from_currency == Currency.USD and to_currency == Currency.CENTS:
            # Convert from USD to cents (multiply by 100)
            result = amount * 100.0
            _LOGGER.debug(
                "Currency conversion: %s %s → %s %s (USD to cents)",
                amount,
                from_currency,
                result,
                to_currency,
            )
            return result

        # Check if we have the rates
        if from_currency not in rates or to_currency not in rates:
            _LOGGER.error(
                "Missing exchange rates for %s → %s", from_currency, to_currency
            )
            raise ValueError(
                f"Missing exchange rates for {from_currency} → {to_currency}"
            )

        # EUR-based conversion: amount / from_rate * to_rate
        from_rate = rates[from_currency]
        to_rate = rates[to_currency]

        result = amount / from_rate * to_rate
        _LOGGER.debug(
            "Currency conversion: %s %s → %s %s (rates: %s, %s)",
            amount,
            from_currency,
            result,
            to_currency,
            from_rate,
            to_rate,
        )

        return result

    def get_exchange_rate_info(self, from_currency=Currency.EUR, to_currency=None):
        """Get exchange rate information between two currencies.

        Centralized implementation that returns consistently formatted exchange rate info.

        Args:
            from_currency: Source currency
            to_currency: Target currency

        Returns:
            Dict with timestamp, rate, and formatted rate information
        """
        # Format timestamp
        last_updated_iso = (
            datetime.datetime.fromtimestamp(
                self.last_update, datetime.timezone.utc
            ).isoformat()
            if self.last_update
            else None
        )

        # If no rates available or missing currencies
        if not self.rates or from_currency not in self.rates:
            return {Attributes.EXCHANGE_RATE_TIMESTAMP: last_updated_iso, "rates": None}

        if to_currency and to_currency not in self.rates:
            _LOGGER.warning("Currency %s not found in exchange rates", to_currency)
            return {
                Attributes.EXCHANGE_RATE_TIMESTAMP: last_updated_iso,
                "rates": None,
                "error": f"Currency {to_currency} not found",
            }

        # Calculate exchange rate
        if to_currency:
            from_rate = self.rates[from_currency]
            to_rate = self.rates[to_currency]
            exchange_rate = to_rate / from_rate

            # Return using keys that will be directly used in attributes
            return {
                "timestamp": last_updated_iso,
                "rate": exchange_rate,
                "formatted": f"1 {from_currency} = {exchange_rate:.4f} {to_currency}",
            }
        else:
            # Return all rates relative to from_currency
            result = {
                Attributes.EXCHANGE_RATE_TIMESTAMP: last_updated_iso,
                "base": from_currency,
                "rates": {},
            }

            for currency, rate in self.rates.items():
                if currency != from_currency:
                    converted_rate = rate / self.rates[from_currency]
                    result["rates"][currency] = converted_rate

            return result

    def register_update_handlers(self, hass):
        """Register update handlers with Home Assistant.

        This looks for new rates on restart and as soon as they are due.

        Args:
            hass: Home Assistant instance
        """
        if not hass:
            _LOGGER.warning(
                "Cannot register update handlers: no Home Assistant instance"
            )
            return

        # Only register handlers once
        if self._handlers_registered:
            _LOGGER.debug("Exchange rate update handlers already registered")
            return

        self.hass = hass

        # Update on startup
        self.hass.bus.async_listen_once("homeassistant_started", self._update_when_due)

        self._update_listeners.append(
            async_track_time_interval(
                self.hass,
                self._update_when_due,
                datetime.timedelta(minutes=ECB.RETRY_INTERVAL_MINUTES),
            )
        )

        self._handlers_registered = True
        _LOGGER.info("Registered exchange rate update handlers")

    async def _update_when_due(self, _: object) -> None:
        """Fetch new rates once they are due, until they are there."""
        if self.rates_day < last_publication(dt_util.utcnow()).date():
            await self.get_rates(force_refresh=True)


# Global instance for reuse
_EXCHANGE_SERVICE = None


async def get_exchange_service(session=None, hass=None):
    """Get the exchange service singleton.

    When ``hass`` is provided we use Home Assistant's shared aiohttp session
    (async_get_clientsession) instead of opening our own -- this follows the
    inject-websession guidance and avoids blocking SSL certificate loading on the
    event loop. The rate cache is stored under the HA config directory so it
    survives container/add-on recreation (e.g. version upgrades). Without
    ``hass`` (standalone scripts/tests), a home-directory path is used.
    """
    global _EXCHANGE_SERVICE

    if _EXCHANGE_SERVICE is None:
        if session is None and hass is not None:
            session = async_get_clientsession(hass)
        cache_file = (
            hass.config.path(EXCHANGE_RATE_CACHE_FILENAME) if hass is not None else None
        )
        _EXCHANGE_SERVICE = ExchangeRateService(session, cache_file=cache_file)
        await _EXCHANGE_SERVICE.get_rates()  # Initialize rates

    return _EXCHANGE_SERVICE
