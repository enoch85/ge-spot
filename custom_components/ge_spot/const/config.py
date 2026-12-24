"""Configuration constants for GE-Spot integration."""


class Config:
    """Configuration keys used in the integration."""

    AREA = "area"
    VAT = "vat"
    INCLUDE_VAT = "include_vat"
    # Price components: (spot × multiplier) + tariff + tax, then VAT on total
    IMPORT_MULTIPLIER = "import_multiplier"  # e.g. 0.1068 for Belgian tariffs
    ADDITIONAL_TARIFF = "additional_tariff"  # Energy provider fees (per kWh)
    ENERGY_TAX = "energy_tax"  # Government levy (per kWh, applied before VAT)
    UPDATE_INTERVAL = "update_interval"
    DISPLAY_UNIT = "display_unit"
    CURRENCY = "currency"
    PRECISION = "precision"

    # Consumption-weighted average ("your own average")
    # Opt-in: entity_id of a cumulative energy sensor (kWh, total_increasing)
    # used to weight spot prices by actual consumption. Empty = feature off.
    ENERGY_ENTITY = "energy_entity"

    # Cache Settings
    CACHE_MAX_ENTRIES = "cache_max_entries"
    CACHE_TTL = "cache_ttl"
    PERSIST_CACHE = "persist_cache"
    CACHE_DIR = "cache_dir"  # Added cache directory config key

    # API & Network
    # API Keys (Sensitive - Handled separately)
    API_KEY = "api_key"

    # Stromligning specific
    CONF_STROMLIGNING_SUPPLIER = "stromligning_supplier"

    # API configuration
    SOURCE_PRIORITY = "source_priority"  # Priority order for data sources
    TIMEZONE_REFERENCE = "timezone_reference"  # Timezone reference for area

    # Export/Production price configuration
    # Export prices use formula: (spot_price × multiplier + offset) × (1 + export_vat)
    EXPORT_ENABLED = "export_enabled"  # Whether to enable export price sensors
    EXPORT_MULTIPLIER = (
        "export_multiplier"  # Multiplier applied to spot price for export
    )
    EXPORT_OFFSET = "export_offset"  # Offset added after multiplier (can be negative)
    EXPORT_VAT = "export_vat"  # VAT rate for export prices (often 0%)
