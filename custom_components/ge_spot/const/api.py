"""API-specific constants for GE-Spot integration."""

from .areas import Area
from ..const.sources import Source
from ..const.time import TimezoneName


class EntsoE:
    """Constants for ENTSO-E API."""

    DOC_TYPE_A44 = "A44"  # Day-ahead prices
    DOC_TYPE_A65 = "A65"  # Generation forecast


class Nordpool:
    """Nordpool API constants."""

    DEFAULT_AREA = Area.NO1
    MARKET_DAYAHEAD = "DayAhead"


class Omie:
    """OMIE API constants."""

    DEFAULT_AREA = Area.ES
    # Cut before the accents: OMIE switches between ISO-8859-1 and UTF-8.
    PRICE_FIELD_ES = "Precio marginal en el sistema espa"
    PRICE_FIELD_PT = "Precio marginal en el sistema portugu"

    # Quarter-hour files, published since October 2025, start with this column.
    QUARTER_HOUR_COLUMN = "H1Q1"
    INTERVAL_MINUTES = 15
    HOURLY_INTERVAL_MINUTES = 60


class Stromligning:
    """Stromligning API constants."""

    DEFAULT_AREA = Area.DK1
    DEFAULT_CURRENCY = "DKK"

    class PriceComponents:
        """Price component keys."""

        ELECTRICITY = "electricity"
        GRID = "grid"
        TAX = "tax"


class Aemo:
    """AEMO API constants."""

    TIMEZONE = "Australia/Brisbane"  # NEM market time is fixed AEST, without DST.
    INTERVAL_MINUTES = 30

    # AEMO regions
    REGIONS = ["NSW1", "QLD1", "SA1", "TAS1", "VIC1"]

    # AEMO Visualization API (real-time current price only)
    SUMMARY_URL = (
        "https://visualisations.aemo.com.au/aemo/apps/api/report/ELEC_NEM_SUMMARY"
    )

    # NEMWEB Pre-dispatch Reports (forecast data with 40+ hour horizon).
    # HTTPS is supported and verified — keep it on TLS for integrity.
    NEMWEB_PREDISPATCH_URL = (
        "https://www.nemweb.com.au/Reports/Current/PredispatchIS_Reports/"
    )

    # NEMWEB file patterns
    PREDISPATCH_FILE_PATTERN = r"PUBLIC_PREDISPATCHIS_(\d{12})_\d{14}\.zip"

    # AEMO data fields
    PRICE_FIELD = "PRICE"
    REGION_FIELD = "REGIONID"
    SETTLEMENT_DATE_FIELD = "SETTLEMENTDATE"
    DATETIME_FIELD = "DATETIME"
    RRP_FIELD = "RRP"

    # AEMO data array names
    SUMMARY_ARRAY = "ELEC_NEM_SUMMARY"
    PRICES_ARRAY = "ELEC_NEM_SUMMARY_PRICES"
    MARKET_NOTICE_ARRAY = "ELEC_NEM_SUMMARY_MARKET_NOTICE"


class ECB:
    """European Central Bank API constants."""

    XML_NAMESPACE_GESMES = "http://www.gesmes.org/xml/2002-08-01"
    XML_NAMESPACE_ECB = "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"

    # New reference rates come at about 16:00 Frankfurt time on every weekday, except
    # Good Friday, Easter Monday and these closing days of TARGET (month, day).
    TIMEZONE = TimezoneName.EUROPE_BERLIN
    PUBLICATION_HOUR = 16
    CLOSING_DAYS = ((1, 1), (5, 1), (12, 25), (12, 26))

    # Time between two looks for new rates from then on, until they are there.
    RETRY_INTERVAL_MINUTES = 10

    # Maximum age of exchange rates once newer ones are due. Older ones risk being
    # materially wrong and must never be used for price conversion. When no rate
    # this fresh is available, conversion is skipped rather than risk wrong
    # prices. 24h = 24 * 60 * 60 = 86400 seconds.
    RATES_MAX_AGE_SECONDS = 24 * 60 * 60


class ComEd:
    """ComEd API constants."""

    # API endpoints
    FIVE_MINUTE_FEED = "5minutefeed"
    CURRENT_HOUR_AVERAGE = "currenthouraverage"

    # Supported areas
    AREAS = ["5minutefeed", "currenthouraverage"]

    # Endpoint mapping
    ENDPOINTS = {
        "5minutefeed": "5minutefeed",
        "currenthouraverage": "currenthouraverage",
    }

    # Base URL
    BASE_URL = "https://hourlypricing.comed.com/api"


class SourceTimezone:
    """Source-specific timezone constants."""

    # Define exact timezones for each API source - never use None or ambiguous values
    API_TIMEZONES = {
        Source.NORDPOOL: TimezoneName.UTC,  # Nordpool timestamps are in UTC (with 'Z' suffix)
        Source.ENERGI_DATA_SERVICE: TimezoneName.EUROPE_COPENHAGEN,  # HourUTC vs HourDK shows UTC+2
        Source.ENTSOE: TimezoneName.UTC,  # Timestamps have 'Z' suffix indicating UTC
        Source.ENERGY_CHARTS: TimezoneName.EUROPE_BERLIN,  # CET/CEST for Energy-Charts API
        Source.OMIE: TimezoneName.EUROPE_MADRID,  # Spanish market uses local time
        Source.AEMO: Aemo.TIMEZONE,
        Source.STROMLIGNING: TimezoneName.EUROPE_COPENHAGEN,  # Danish service, uses consistent local time
        Source.COMED: TimezoneName.AMERICA_CHICAGO,  # ComEd uses Chicago time
    }

    # Define API-specific datetime formats for parsing if needed
    API_FORMATS = {
        Source.NORDPOOL: "%Y-%m-%dT%H:%M:%S.%fZ",  # ISO format with milliseconds and Z suffix
        Source.ENERGI_DATA_SERVICE: "%Y-%m-%dT%H:%M:%S",  # ISO format without timezone
        Source.ENTSOE: "%Y%m%d%H%M",  # ENTSOE numeric format
        Source.ENERGY_CHARTS: "%Y-%m-%d",  # ISO date format for Energy-Charts
        Source.OMIE: "%d/%m/%Y %H:%M:%S",  # European date format
        Source.AEMO: "%Y-%m-%dT%H:%M:%S",  # ISO format without timezone
        Source.STROMLIGNING: "%Y-%m-%dT%H:%M:%S.%fZ",  # ISO format with milliseconds
        Source.COMED: "%Y-%m-%dT%H:%M:%S",  # ISO format without timezone
    }


class Amber:
    """Amber Energy API constants."""

    # Base URL for Amber API
    BASE_URL = "https://api.amber.com.au/v1"

    # Default currency for Australia
    DEFAULT_CURRENCY = "AUD"

    # Amber API constants
    PRICE_FIELD = "perKwh"
    TIMESTAMP_FIELD = "date"

    # Australian regions
    REGIONS = ["NSW", "QLD", "SA", "TAS", "VIC"]
