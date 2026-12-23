"""The current price of ComEd, which publishes a price 5 to 10 minutes after the fact."""

from typing import Dict, Optional
from unittest.mock import Mock

import pytest
from freezegun import freeze_time

from custom_components.ge_spot.const.sources import Source
from custom_components.ge_spot.coordinator.data_models import IntervalPriceData
from custom_components.ge_spot.timezone.service import TimezoneService


@pytest.mark.parametrize(
    "now,source,prices,expected",
    [
        ("2026-12-23 14:02-06:00", Source.COMED, {"13:45": 1.0, "14:00": 2.0}, 2.0),
        ("2026-12-23 14:02-06:00", Source.COMED, {"13:30": 3.0, "13:45": 1.0}, 1.0),
        ("2026-12-23 14:02-06:00", Source.COMED, {"13:30": 3.0}, None),
        ("2026-12-23 14:02-06:00", Source.NORDPOOL, {"13:45": 1.0}, None),
        # Clocks went back: 01:45 may be the first pass, 75 minutes ago
        ("2026-11-01 02:02-06:00", Source.COMED, {"01:45": 1.0}, None),
    ],
)
def test_comed_starts_an_interval_with_the_price_before(
    now: str,
    source: str,
    prices: Dict[str, float],
    expected: Optional[float],
) -> None:
    """Test ComEd's delay is bridged, but by no more than one interval."""
    hass = Mock(config=Mock(time_zone="America/Chicago"))
    data = IntervalPriceData(
        today_interval_prices=prices,
        today_raw_prices=prices,
        export_today_prices=prices,
        export_enabled=True,
        source=source,
        _tz_service=TimezoneService(hass, area="5minutefeed", config={}),
    )
    with freeze_time(now):
        assert data.current_price == expected
        assert data.current_raw_price == expected
        assert data.export_current_price == expected
