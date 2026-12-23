"""Standardized data structure for price data."""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass, asdict, field


@dataclass
class IntervalPrice:
    """Price data for a single time interval."""

    datetime: str  # ISO format datetime string
    price: float
    interval_key: str  # Format: HH:MM
    currency: str
    timezone: str
    source: str
    vat_included: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


@dataclass
class PriceStatistics:
    """Price statistics.

    Note: Statistics should only be calculated when sufficient data is available.
    Use DataValidity to check data coverage instead of checking these statistics.
    """

    avg: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None
    min_timestamp: Optional[str] = None  # ISO format datetime string for min price
    max_timestamp: Optional[str] = None  # ISO format datetime string for max price

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


@dataclass
class PeakHourStatistics(PriceStatistics):
    """Peak hour statistics."""

    hours: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return asdict(self)


@dataclass
class StandardizedPriceData:
    """Standardized price data format for all API implementations."""

    source: str
    area: str
    currency: str
    fetched_at: str  # ISO format datetime string
    reference_time: Optional[str] = None  # ISO format datetime string
    today_interval_prices: Dict[str, float] = field(
        default_factory=dict
    )  # Key: HH:MM, Value: price
    raw_prices: List[IntervalPrice] = field(default_factory=list)
    current_price: Optional[float] = None
    next_interval_price: Optional[float] = None
    api_timezone: Optional[str] = None
    current_interval_key: Optional[str] = None
    next_interval_key: Optional[str] = None
    statistics: Optional[PriceStatistics] = None
    peak_hours: Optional[PeakHourStatistics] = None
    off_peak_hours: Optional[PeakHourStatistics] = None
    vat_rate: Optional[float] = None
    vat_included: bool = False
    raw_data: Any = None  # Original API response
    has_tomorrow_prices: bool = False  # Whether we have complete data for tomorrow
    tomorrow_prices_expected: bool = (
        False  # Whether tomorrow's prices are expected to be available
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary format.

        Returns:
            Dictionary representation of the data
        """
        result = {
            "source": self.source,
            "area": self.area,
            "currency": self.currency,
            "fetched_at": self.fetched_at,
            "today_interval_prices": self.today_interval_prices,
            "current_price": self.current_price,
            "next_interval_price": self.next_interval_price,
            "vat_included": self.vat_included,
            "has_tomorrow_prices": self.has_tomorrow_prices,
            "tomorrow_prices_expected": self.tomorrow_prices_expected,
        }

        # Add optional fields if set
        if self.reference_time:
            result["reference_time"] = self.reference_time

        if self.api_timezone:
            result["api_timezone"] = self.api_timezone

        if self.current_interval_key:
            result["current_interval_key"] = self.current_interval_key

        if self.next_interval_key:
            result["next_interval_key"] = self.next_interval_key

        if self.vat_rate is not None:
            result["vat_rate"] = self.vat_rate

        # Add statistics if available
        if self.statistics:
            result["statistics"] = self.statistics.to_dict()

        if self.peak_hours:
            result["peak_hours"] = self.peak_hours.to_dict()

        if self.off_peak_hours:
            result["off_peak_hours"] = self.off_peak_hours.to_dict()

        # Add raw prices
        if self.raw_prices:
            result["raw_prices"] = [price.to_dict() for price in self.raw_prices]

        return result
