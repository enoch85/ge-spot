"""A day can start in the source's day before."""

from datetime import datetime, timedelta, timezone

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.ge_spot.api.energy_charts import EnergyChartsAPI
from custom_components.ge_spot.const.network import Network
from custom_components.ge_spot.const.time import TimeInterval
from custom_components.ge_spot.timezone.service import TimezoneService


@pytest.mark.parametrize(
    "area,home,requests",
    [
        # Greece has no time zone in GE-Spot, so its day is Home Assistant's
        ("GR", "Europe/Athens", 2),
        # Sweden has one, so its day is not
        ("SE4", "Europe/Helsinki", 1),
    ],
)
async def test_all_of_today(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    area: str,
    home: str,
    requests: int,
) -> None:
    """Energy-Charts has days in CET, so midnight in Athens is at 23:00."""
    freezer.move_to("2026-12-23T10:00:00Z")
    await hass.config.async_set_time_zone(home)
    step = timedelta(minutes=TimeInterval.get_interval_minutes())
    per_day = TimeInterval.get_intervals_per_day()
    for first, last in ((22, 22), (23, 24)):
        start = datetime(2026, 12, first - 1, 23, tzinfo=timezone.utc)
        times = [start + i * step for i in range((last - first + 1) * per_day)]
        aioclient_mock.get(
            f"{Network.URLs.ENERGY_CHARTS}/price"
            f"?bzn={area}&start=2026-12-{first}&end=2026-12-{last}",
            json={
                "unix_seconds": [int(time.timestamp()) for time in times],
                "price": [50.0] * len(times),
                "unit": "EUR / megawatt_hour",
            },
        )

    service = TimezoneService(hass, area)
    api = EnergyChartsAPI({"area": area}, async_get_clientsession(hass), service)
    prices = api.parser.parse(await api.fetch_raw_data(area))["interval_raw"]
    midnight = datetime(2026, 12, 23, tzinfo=service.target_timezone)
    today = [midnight.astimezone(timezone.utc) + i * step for i in range(per_day)]
    assert {time.isoformat() for time in today} <= set(prices)
    assert aioclient_mock.call_count == requests
