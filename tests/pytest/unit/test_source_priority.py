"""The source in use while the first one in the list has only part of the prices."""

import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple
from unittest.mock import AsyncMock, patch

import pytest
from freezegun import freeze_time
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.ge_spot.const.config import Config
from custom_components.ge_spot.const.currencies import Currency
from custom_components.ge_spot.const.network import Network
from custom_components.ge_spot.const.sources import Source
from custom_components.ge_spot.const.time import TimeInterval
from custom_components.ge_spot.coordinator import unified_price_manager

NORDPOOL, ENERGY_CHARTS, ENTSOE = Source.NORDPOOL, Source.ENERGY_CHARTS, Source.ENTSOE

# Hours since midnight that a source has prices for
Hours = Optional[Tuple[int, int]]
TODAY, TOMORROW, BOTH_DAYS, PAST = (0, 24), (24, 48), (0, 48), (-48, -24)
# West of Central Europe, the market day ends before the local one
MARKET_DAYS = (0, 47)


def serve(api: AiohttpClientMocker, source: str, hours: Hours) -> str:
    """Answer the requests to a source with prices for these hours."""
    first, end = (
        datetime(2026, 12, 22, 23, tzinfo=timezone.utc) + timedelta(hours=hour)
        for hour in hours or (0, 0)
    )
    step = timedelta(minutes=TimeInterval.get_interval_minutes())
    starts = [first + n * step for n in range((end - first) // step)]
    prices = [
        {"deliveryStart": start.isoformat(), "entryPerArea": {"NL": 100}}
        for start in starts
    ]
    seconds = [int(start.timestamp()) for start in starts]
    url, reply = {
        NORDPOOL: (Network.URLs.NORDPOOL, {"json": {"multiAreaEntries": prices}}),
        ENERGY_CHARTS: (
            f"{Network.URLs.ENERGY_CHARTS}/price",
            {"json": {"unix_seconds": seconds, "price": [100] * len(seconds)}},
        ),
        ENTSOE: (
            Network.URLs.ENTSOE,
            {
                "text": '<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16'
                ':451-3:publicationdocument:7:3"><TimeSeries><curveType>A03</curveType>'
                f"<Period><timeInterval><start>{first:%Y-%m-%dT%H:%MZ}</start>"
                f"<end>{end:%Y-%m-%dT%H:%MZ}</end></timeInterval><resolution>"
                f"{TimeInterval.DEFAULT}</resolution><Point><position>1</position><price.amount>100"
                "</price.amount></Point></Period></TimeSeries>"
                "</Publication_MarketDocument>"
            },
        ),
    }[source]
    api.get(url, **(reply if hours else {"status": 404}))
    return url


@pytest.mark.parametrize(
    "sources,expected",
    [
        ({NORDPOOL: TODAY, ENERGY_CHARTS: TODAY}, NORDPOOL),
        ({NORDPOOL: MARKET_DAYS, ENERGY_CHARTS: TODAY}, NORDPOOL),
        ({NORDPOOL: MARKET_DAYS, ENERGY_CHARTS: (1, 48)}, NORDPOOL),
        ({NORDPOOL: TODAY, ENERGY_CHARTS: (1, 47)}, ENERGY_CHARTS),
        ({NORDPOOL: (1, 24), ENERGY_CHARTS: TODAY, ENTSOE: TODAY}, ENERGY_CHARTS),
        # Without the current price
        ({NORDPOOL: (16, 47), ENERGY_CHARTS: TODAY}, ENERGY_CHARTS),
        ({NORDPOOL: TODAY, ENERGY_CHARTS: None, ENTSOE: BOTH_DAYS}, ENTSOE),
        ({NORDPOOL: TODAY, ENERGY_CHARTS: PAST, ENTSOE: BOTH_DAYS}, ENTSOE),
        ({NORDPOOL: TODAY, ENERGY_CHARTS: TOMORROW, ENTSOE: BOTH_DAYS}, ENTSOE),
        ({NORDPOOL: MARKET_DAYS, ENERGY_CHARTS: TODAY, ENTSOE: BOTH_DAYS}, ENTSOE),
        # The search ends at prices for both days, or at those missing for today
        (
            {NORDPOOL: TODAY, ENERGY_CHARTS: MARKET_DAYS, ENTSOE: BOTH_DAYS},
            ENERGY_CHARTS,
        ),
        (
            {NORDPOOL: TOMORROW, ENERGY_CHARTS: TODAY, ENTSOE: BOTH_DAYS},
            ENERGY_CHARTS,
        ),
    ],
)
async def test_source_for_partial_prices(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    sources: Dict[str, Hours],
    expected: str,
) -> None:
    """In the afternoon, when the prices of tomorrow are expected."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    urls = {
        source: serve(aioclient_mock, source, sources[source]) for source in sources
    }
    config = {Config.SOURCE_PRIORITY: list(sources), Config.API_KEY: "key"}
    service = AsyncMock(get_rates=AsyncMock(return_value={Currency.EUR: 1}))
    with (
        freeze_time("2026-12-23T14:05:00Z", tick=True) as clock,
        patch.object(
            unified_price_manager, "get_exchange_service", return_value=service
        ),
        patch.dict(unified_price_manager._LAST_FETCH_TIME, clear=True),
    ):
        price_manager = unified_price_manager.UnifiedPriceManager(
            hass, "NL", Currency.EUR, config
        )
        price_manager._using_cached_data = True
        price_manager._failed_sources = dict.fromkeys(sources, dt_util.now())
        assert (await price_manager.fetch_data()).source == expected
        # Past the grace period after a start, in which it always asks again
        clock.tick(timedelta(minutes=6))
        cached = await price_manager.fetch_data()
    assert (cached.source, cached.using_cached_data) == (expected, True)
    requests = " ".join(str(url) for _, url, _, _ in aioclient_mock.mock_calls)
    asked = [source for source in sources if urls[source] in requests]
    assert price_manager._attempted_sources == asked
    working = sorted(s for s in asked if sources[s] not in (None, PAST))
    assert price_manager.get_validated_sources() == working
    assert expected in cached._validated_sources
    assert not price_manager._using_cached_data
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
