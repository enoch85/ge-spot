"""Network-related constants for GE-Spot integration."""

from .time import TimeInterval


class Network:
    """Network-related constants."""

    class Defaults:
        """Default network parameters."""

        # Exponential backoff configuration for source retry
        # Timeout progression: 5s → 15s → 45s (factor of 3)
        # Total max time per source: 5s + 15s + 45s = 65 seconds
        #
        # Rationale: Real-world API calls during peak hours (13:00-15:00 CET) need:
        #   - DNS + TCP + TLS: ~1s
        #   - API processing: 3-10s (normal) or 5-15s (peak load)
        #   - Data transfer: ~0.5s
        # First attempt at 5s catches most requests, reducing unnecessary retries
        RETRY_BASE_TIMEOUT = 5  # Initial timeout: 5 seconds
        RETRY_TIMEOUT_MULTIPLIER = 3  # Each retry: 3x previous (5s → 15s → 45s)
        RETRY_COUNT = 3  # Total attempts per source

        # HTTP layer timeout (for individual network requests)
        # This is a safety net - FallbackManager controls the actual timeout strategy
        # Must be higher than max FallbackManager timeout (45s) to avoid conflicts
        HTTP_TIMEOUT = 60  # seconds - safety net for slowest possible requests

        # A request that fails with a server error or a dropped connection is
        # repeated once after a short pause. Missing data, rate limits (429)
        # and auth errors are not retried.
        TRANSIENT_HTTP_STATUSES = (500, 502, 503, 504)
        TRANSIENT_RETRY_COUNT = 1
        TRANSIENT_RETRY_DELAY_SECONDS = 1

        CACHE_TTL = 21600  # 6 hours in seconds
        USER_AGENT = "HomeAssistantGESpot/1.0"

        # Rate limiting constants
        MIN_UPDATE_INTERVAL_MINUTES = 15  # Minimum time between fetches (normal hours)
        SPECIAL_WINDOW_MIN_INTERVAL_MINUTES = (
            5  # Minimum time between fetches during special windows (more API-friendly)
        )
        STANDARD_UPDATE_INTERVAL_MINUTES = 30  # Standard interval
        MISSING_HOURS_RETRY_INTERVAL_MINUTES = (
            5  # Minimum time between attempts to fill missing hours
        )
        GRACE_PERIOD_MINUTES = (
            5  # Grace period after reload/startup for lenient validation
        )

        # Time conversion constants
        SECONDS_PER_MINUTE = 60  # Seconds in a minute (for time calculations)
        SECONDS_PER_HOUR = 3600  # Seconds in an hour (for time calculations)

        # Retry cutoff time (stop retrying late at night)
        RETRY_CUTOFF_TIME_HOUR = 23  # Hour to stop retrying (23:50)
        RETRY_CUTOFF_TIME_MINUTE = 50  # Minute to stop retrying

        # Cache TTL for short-term caching (1 hour)
        CACHE_DEFAULT_TTL_SECONDS = 3600  # Default TTL for short-term cache entries

        # Special time windows for updates
        # During these windows, rate limiting is more lenient (1 min vs 15 min) to catch new data quickly
        SPECIAL_HOUR_WINDOWS = [
            (0, 1),  # 00:00-01:00 - For today's new prices
            (
                13,
                15,
            ),  # 13:00-15:00 - For tomorrow's data (most EU markets publish around 13:00-14:00 CET)
        ]

        # Data validity settings (interval counts derived from TimeInterval so
        # they stay correct if the interval resolution changes).
        # Fetch when fewer than ~2 hours of intervals remain.
        DATA_SAFETY_BUFFER_INTERVALS = TimeInterval.get_intervals_per_hour() * 2
        # Require at least ~80% of a day's intervals to treat tomorrow "complete".
        REQUIRED_TOMORROW_INTERVALS = int(TimeInterval.get_intervals_per_day() * 0.8)

    class URLs:
        """Base URLs for various APIs."""

        NORDPOOL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices"
        ENTSOE = "https://web-api.tp.entsoe.eu/api"
        STROMLIGNING = "https://stromligning.dk/api/prices"
        STROMLIGNING_SUPPLIERS = "https://stromligning.dk/api/suppliers"
        ECB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
        OMIE_TEMPLATE = "https://www.omie.es/sites/default/files/dados/AGNO_{year}/MES_{month}/TXT/INT_PBC_EV_H_1_{day}_{month}_{year}_{day}_{month}_{year}.TXT"
        ENERGY_CHARTS = "https://api.energy-charts.info"


class ContentType:
    """Content type constants."""

    JSON = "application/json"
    XML = "application/xml;charset=UTF-8"
    TEXT = "text/plain"


class NetworkErrorType:
    """Network error type constants for error classification."""

    CONNECTIVITY = "connectivity"  # Network connectivity issues
    RATE_LIMIT = "rate_limit"  # Rate limiting or throttling
    AUTHENTICATION = "authentication"  # Authentication or authorization issues
    SERVER = "server"  # Server-side errors
    DATA_FORMAT = "data_format"  # Data parsing or format issues
    TIMEOUT = "timeout"  # Request timeout
    DNS = "dns"  # DNS resolution issues
    SSL = "ssl"  # SSL/TLS issues
    UNKNOWN = "unknown"  # Unclassified errors


class RetryStrategy:
    """Retry strategy constants."""

    EXPONENTIAL_BACKOFF = "exponential_backoff"  # Exponential backoff with jitter
    LINEAR_BACKOFF = "linear_backoff"  # Linear backoff
    CONSTANT_DELAY = "constant_delay"  # Constant delay between retries
    FIBONACCI_BACKOFF = "fibonacci_backoff"  # Fibonacci sequence backoff
