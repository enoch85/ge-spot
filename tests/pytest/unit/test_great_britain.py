"""Great Britain has its own market at Nord Pool, in GBP and with whole hours."""

from datetime import datetime, timedelta, timezone
from typing import List, Tuple

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.ge_spot.api import get_sources_for_region
from custom_components.ge_spot.api.entsoe import EntsoeAPI
from custom_components.ge_spot.api.nordpool import NordpoolAPI
from custom_components.ge_spot.config_flow.schemas import get_options_schema
from custom_components.ge_spot.const.config import Config
from custom_components.ge_spot.const.network import Network
from custom_components.ge_spot.const.sources import Source
from custom_components.ge_spot.const.time import TimeInterval


def test_no_irish_prices() -> None:
    """The zone code that ENTSO-E gets for GB is Ireland's."""
    assert get_sources_for_region("GB") == [Source.NORDPOOL]


@pytest.mark.parametrize(
    "saved,shown", [([Source.ENTSOE], [Source.NORDPOOL]), ([], [])]
)
def test_old_entry_can_save_its_options(saved: List[str], shown: List[str]) -> None:
    """It has only ENTSO-E, which is not in the list any more."""
    old = {Config.SOURCE_PRIORITY: saved}
    form = get_options_schema(old, get_sources_for_region("GB"), "GB")
    assert form({})[Config.SOURCE_PRIORITY] == shown


@pytest.mark.parametrize(
    "now,area,market,delivery_area,currency,minutes,days",
    [
        ("15:00", "GB", "N2EX_DayAhead", "UK", "GBP", 60, (23, 24)),
        # Nord Pool's day has changed, the British one has not
        ("23:10", "GB", "N2EX_DayAhead", "UK", "GBP", 60, (23, 24)),
        (
            "15:00",
            "FI",
            "DayAhead",
            "FI",
            "EUR",
            TimeInterval.get_interval_minutes(),
            (22, 23, 24),
        ),
    ],
)
async def test_prices_of_the_market(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    now: str,
    area: str,
    market: str,
    delivery_area: str,
    currency: str,
    minutes: int,
    days: Tuple[int, ...],
) -> None:
    """Every interval gets the price that applies to it."""
    freezer.move_to(f"2026-12-23T{now}:00Z")
    expected = {}
    for day in days:
        start = datetime(2026, 12, day - 1, 23, tzinfo=timezone.utc)
        entries = [
            {
                "deliveryStart": f"{start + timedelta(minutes=m):%Y-%m-%dT%H:%M:%SZ}",
                "entryPerArea": {delivery_area: day * 10000 + m},
            }
            for m in range(0, 24 * 60, minutes)
        ]
        aioclient_mock.get(
            f"{Network.URLs.NORDPOOL}?currency={currency}&date=2026-12-{day}"
            f"&market={market}&deliveryArea={delivery_area}",
            json={"multiAreaEntries": entries},
        )
        for m in range(0, 24 * 60, TimeInterval.get_interval_minutes()):
            interval = (start + timedelta(minutes=m)).isoformat()
            expected[interval] = day * 10000 + m // minutes * minutes

    api = NordpoolAPI({"area": area}, session=async_get_clientsession(hass))
    result = api.parser.parse(await api.fetch_raw_data(area))
    assert result["interval_raw"] == expected
    assert result["currency"] == currency


def test_first_hour_in_finland() -> None:
    """ENTSO-E has days in CET, so the Finnish day starts in the one before."""
    now = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc)
    api = EntsoeAPI({"area": "FI"})
    assert api.needs_extended_date_range("UTC", now)["need_yesterday"]
