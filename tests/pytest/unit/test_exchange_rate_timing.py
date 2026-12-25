"""New exchange rates are fetched when the ECB publishes them, and used at once."""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.ge_spot.const.config import Config
from custom_components.ge_spot.const.network import Network
from custom_components.ge_spot.const.sources import Source
from custom_components.ge_spot.coordinator import unified_price_manager
from custom_components.ge_spot.utils.exchange_service import (
    ExchangeRateService,
    last_publication,
)

ECB_XML = (
    '<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" '
    'xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube>'
    '<Cube time="{day}"><Cube currency="SEK" rate="{rate}"/>'
    '<Cube currency="DKK" rate="{rate}"/></Cube></Cube></gesmes:Envelope>'
)


def publish(api: AiohttpClientMocker, day: str, rate: float = 11) -> None:
    """Let the ECB answer with the rates of this day from now on."""
    api.clear_requests()
    api.get(Network.URLs.ECB, text=ECB_XML.format(day=day, rate=rate))


@pytest.fixture
def service(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, tmp_path: Path
) -> ExchangeRateService:
    """Provide the service with an empty cache file."""
    return ExchangeRateService(async_get_clientsession(hass), str(tmp_path / "rates"))


@pytest.mark.parametrize(
    "now,day",
    [
        ("2026-12-24T14:59:00+00:00", "2026-12-23"),
        ("2026-12-24T15:00:00+00:00", "2026-12-24"),
        # Christmas and a weekend
        ("2026-12-28T14:59:00+00:00", "2026-12-24"),
        ("2026-12-28T15:00:00+00:00", "2026-12-28"),
        ("2027-01-01T20:00:00+00:00", "2026-12-31"),
        # Easter, with the change to summer time
        ("2027-03-26T20:00:00+00:00", "2027-03-25"),
        ("2027-03-30T13:59:00+00:00", "2027-03-25"),
        ("2027-03-30T14:00:00+00:00", "2027-03-30"),
        ("2026-05-01T20:00:00+00:00", "2026-04-30"),
    ],
)
def test_last_publication(now: str, day: str) -> None:
    """16:00 Frankfurt time, on days when the ECB publishes rates."""
    due = last_publication(datetime.fromisoformat(now))
    assert (due.date().isoformat(), due.hour, due.minute) == (day, 16, 0)


async def test_requests_only_while_new_rates_are_due(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    service: ExchangeRateService,
) -> None:
    """Six days: the ECB is early on the 23rd and the 28th, and late on the 24th."""
    published = {
        "2026-12-23": "2026-12-23T14:56:00+00:00",
        "2026-12-24": "2026-12-24T15:25:00+00:00",
        "2026-12-28": "2026-12-28T14:56:00+00:00",
    }
    now = datetime(2026, 12, 23, 14, 57, tzinfo=timezone.utc)
    freezer.move_to(now)
    publish(aioclient_mock, "2026-12-23")
    service.register_update_handlers(hass)
    await service.get_rates()
    hass.bus.async_fire("homeassistant_started")
    await hass.async_block_till_done()
    assert len(aioclient_mock.mock_calls) == 1

    asked = []
    while now < datetime(2026, 12, 29, 14, 50, tzinfo=timezone.utc):
        now += timedelta(minutes=10)
        day = max(d for d, at in published.items() if datetime.fromisoformat(at) <= now)
        publish(aioclient_mock, day)
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
        asked += [now.strftime("%d %H:%M")] * len(aioclient_mock.mock_calls)
    service._update_listeners.pop()()
    assert asked == ["24 15:07", "24 15:17", "24 15:27", "28 15:07"]

    # A restart asks only if newer rates than those in the file are due
    for day, requests in (("2026-12-28", 0), ("2026-12-29", 1)):
        publish(aioclient_mock, day)
        restarted = ExchangeRateService(service.session, service.cache_file)
        await restarted.get_rates()
        restarted.register_update_handlers(hass)
        hass.bus.async_fire("homeassistant_started")
        await hass.async_block_till_done()
        restarted._update_listeners.pop()()
        assert len(aioclient_mock.mock_calls) == requests
        freezer.tick(timedelta(minutes=20))


async def test_a_broken_file_does_not_stop_the_fetch(
    aioclient_mock: AiohttpClientMocker, service: ExchangeRateService
) -> None:
    """Like one with a date that does not exist."""
    file = {"rates": {"SEK": 10}, "timestamp": 0, "rates_day": "2026-02-30"}
    Path(service.cache_file).write_text(json.dumps(file))
    publish(aioclient_mock, "2026-12-24")
    assert (await service.get_rates())["SEK"] == 11


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize(
    "fetched,day,now,known",
    [
        # Newer ones are due on the 28th, and may be a day late
        ("2026-12-24T14:57:00", "2026-12-24", "2026-12-29T14:59:00", True),
        ("2026-12-24T14:57:00", "2026-12-24", "2026-12-29T15:01:00", False),
        # Newer ones were due already
        ("2026-12-24T15:07:00", "2026-12-23", "2026-12-25T15:06:00", True),
        ("2026-12-24T15:07:00", "2026-12-23", "2026-12-25T15:08:00", False),
    ],
)
async def test_a_failed_fetch_keeps_the_last_rates(
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    service: ExchangeRateService,
    restart: bool,
    fetched: str,
    day: str,
    now: str,
    known: bool,
) -> None:
    """For a day, or until newer ones are due since a day. The log says it once."""
    freezer.move_to(fetched)
    publish(aioclient_mock, day)
    await service.get_rates()

    freezer.move_to(now)
    if restart:
        service = ExchangeRateService(service.session, service.cache_file)
    for answer in ("Maintenance", ECB_XML.replace("currency", "other")):
        aioclient_mock.clear_requests()
        aioclient_mock.get(
            Network.URLs.ECB, text=answer.format(day="2026-12-28", rate=1)
        )
        assert ("SEK" in await service.get_rates(force_refresh=True)) == known
    logged = [r.levelno for r in caplog.records if r.name.startswith("custom_comp")]
    alarms = [level for level in logged if level >= logging.WARNING]
    assert alarms == ([] if known else [logging.ERROR])


# Every quarter hour of the 23rd and the 24th: 100 EUR/MWh and 1.1 DKK/kWh
STARTS = [
    (datetime(2026, 12, 22, 23) + timedelta(minutes=15 * i)).isoformat() + "Z"
    for i in range(192)
]
NORDPOOL = {
    "multiAreaEntries": [
        {"deliveryStart": start, "entryPerArea": {"SE4": 100}} for start in STARTS
    ]
}
ENTSOE = (
    '<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-3:'
    'publicationdocument:7:3"><TimeSeries><curveType>A03</curveType><Period>'
    "<timeInterval><start>2026-12-22T23:00Z</start><end>2026-12-24T23:00Z</end>"
    "</timeInterval><resolution>PT15M</resolution><Point><position>1</position>"
    "<price.amount>100</price.amount></Point></Period></TimeSeries>"
    "</Publication_MarketDocument>"
)
STROMLIGNING = {
    "prices": [
        {
            "date": start,
            "price": {"value": 1.1},
            "details": {"electricity": {"value": 1.1}},
        }
        for start in STARTS
    ]
}


@pytest.mark.parametrize(
    "area,currency,source,old,new",
    [
        ("SE4", "SEK", Source.NORDPOOL, 1.1, 1.2),
        ("NO1", "SEK", Source.ENTSOE, 1.1, 1.2),
        ("DK1", "EUR", Source.STROMLIGNING, 0.1, 1.1 / 12),
        ("SE4", "EUR", Source.NORDPOOL, 0.1, 0.1),
    ],
)
async def test_new_rates_reach_the_cached_prices(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    service: ExchangeRateService,
    area: str,
    currency: str,
    source: str,
    old: float,
    new: float,
) -> None:
    """Today's and tomorrow's prices change without another request for prices."""
    freezer.move_to("2026-12-23T14:05:00+00:00")
    config: Dict[str, Any] = {
        Config.SOURCE_PRIORITY: [source],
        Config.DISPLAY_UNIT: "decimal",
        Config.VAT: 0.25,
        Config.API_KEY: "key",
    }
    aioclient_mock.get(Network.URLs.ENTSOE, text=ENTSOE)
    aioclient_mock.get(Network.URLs.NORDPOOL, json=NORDPOOL)
    aioclient_mock.get(Network.URLs.STROMLIGNING, json=STROMLIGNING)
    service.rates = {"EUR": 1.0, "SEK": 11.0, "DKK": 11.0}
    service.last_update = datetime.now(timezone.utc).timestamp()
    manager = unified_price_manager.UnifiedPriceManager(hass, area, currency, config)
    with (
        patch.object(
            unified_price_manager, "get_exchange_service", return_value=service
        ),
        patch.dict(unified_price_manager._LAST_FETCH_TIME, clear=True),
    ):
        await manager.fetch_data()
        aioclient_mock.clear_requests()
        processor = manager._data_processor
        with (
            patch.object(processor, "process", wraps=processor.process) as process,
            patch.object(processor, "_get_parser", return_value=None),
        ):
            for rates, price, conversions in (
                (service.rates, old, 0),
                ({"EUR": 1.0, "SEK": 12.0, "DKK": 12.0}, new, old != new),
                # The ECB may leave out a currency
                ({"EUR": 1.0}, new, old != new),
            ):
                service.rates = rates
                for _ in range(2):
                    data = await manager.fetch_data()
                    for prices, expected in (
                        (data.today_interval_prices, price * 1.25),
                        (data.tomorrow_interval_prices, price * 1.25),
                        (data.today_raw_prices, price),
                        (data.tomorrow_raw_prices, price),
                    ):
                        assert [*prices.values()] == pytest.approx([expected] * 96)
                    assert process.await_count == conversions
    assert not aioclient_mock.mock_calls
