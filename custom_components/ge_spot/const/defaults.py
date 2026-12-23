"""Default values for GE-Spot integration."""

from .display import DisplayUnit
from .time import TimezoneReference


class Defaults:
    """Default configuration values."""

    VAT = 0.0  # Default VAT rate as decimal (0.25 = 25%)
    INCLUDE_VAT = False  # Whether to include VAT by default
    IMPORT_MULTIPLIER = 1.0  # Default multiplier for import prices (1.0 = no scaling)
    ADDITIONAL_TARIFF = 0.0  # Default additional tariff (transfer fees, etc.) per kWh
    ENERGY_TAX = 0.0  # Default energy tax per kWh (applied before VAT)
    UPDATE_INTERVAL = 0.5  # Minutes; refresh cached states, API cadence is separate.
    # Display & Formatting
    DISPLAY_UNIT = DisplayUnit.DECIMAL
    PRECISION = 4

    # Cache Settings
    # Cache - 3 days = 4320 minutes (prices valid 24-72h)
    CACHE_TTL = 60 * 24 * 3  # minutes
    # Max entries: 3 days × 24h × 4 intervals × ~12 areas = ~3500
    CACHE_MAX_ENTRIES = 3500
    # Disk persistence disabled to avoid blocking I/O in HA event loop
    # Cache is in-memory only (cleared on reload), enable via config if needed.
    # See: https://developers.home-assistant.io/docs/asyncio_blocking_op...
    PERSIST_CACHE = False
    CACHE_DIR = "cache"  # Cache directory for persistent storage (if enabled)

    # API & Network

    # Timezone defaults
    TIMEZONE_REFERENCE = TimezoneReference.DEFAULT

    # Export/Production price defaults
    # Export prices use formula: (spot_price × multiplier + offset) × (1 + export_vat)
    # Default multiplier of 1.0 means export price equals spot price before offset/VAT
    EXPORT_ENABLED = False  # Export sensors disabled by default
    EXPORT_MULTIPLIER = 1.0  # Default multiplier (1.0 = no scaling)
    EXPORT_OFFSET = 0.0  # Default offset (0.0 = no offset)
    EXPORT_VAT = 0.0  # Default export VAT (0.0 = no VAT, common for feed-in)
