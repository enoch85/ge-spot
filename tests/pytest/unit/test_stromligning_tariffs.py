"""The tariffs of a grid company go on top of the spot price of every source."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Generator, List, Optional
from unittest.mock import AsyncMock, patch

import pytest
from freezegun import freeze_time
from freezegun.api import TickingDateTimeFactory
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry, get_schema_suggested_value
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from custom_components.ge_spot.const import DOMAIN
from custom_components.ge_spot.const.config import Config
from custom_components.ge_spot.const.currencies import Currency
from custom_components.ge_spot.const.display import DisplayUnit
from custom_components.ge_spot.const.network import Network
from custom_components.ge_spot.const.sources import Source
from custom_components.ge_spot.coordinator import unified_price_manager

SOURCES = [Source.NORDPOOL, Source.STROMLIGNING]
SUPPLIERS = Network.URLs.STROMLIGNING_SUPPLIERS
PRICES = f"{Network.URLs.STROMLIGNING}?priceArea=DK1"
TARIFFS = f"{PRICES}&supplierId=west_net&forecast=true&aggregation=1h"

# Spot price 1, the user's own tariff and tax 0.5 and 0.1. The tariffs rise: at 10:00
# on the first two days and in their last hour, 23:00 on the third day
WITH_TARIFFS = [(1 + tariffs) * 1.25 for tariffs in (0.2, 0.44, 0.81)]
WITH_OWN_TARIFF = (1 + 0.5 + 0.1) * 1.25


def prices(minutes: int, days: int, system_tariff: float = 0.05) -> Dict[str, Any]:
    """Provide Strømligning's prices, with a tariff that rises by 0.01 each hour."""
    day_start = datetime(2026, 12, 22, 23, tzinfo=timezone.utc)
    items = []
    for start in range(0, days * 24 * 60, minutes):
        date = day_start + timedelta(minutes=start)
        details = {
            "electricity": {"value": 1},
            "surcharge": {"value": 0},
            "transmission": {
                "systemTariff": {"value": system_tariff},
                "netTariff": {"value": 0.04},
            },
            "electricityTax": {"value": 0.01},
            "distribution": {"value": start // 60 / 100},
        }
        items.append(
            {
                "date": date.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "price": {"value": 1.1 + start // 60 / 100},
                "details": details,
            }
        )
    return {"priceArea": "DK1", "prices": items}


ENTSOE = (
    '<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-3:'
    'publicationdocument:7:3"><TimeSeries><curveType>A03</curveType><Period>'
    "<timeInterval><start>2026-12-22T23:00Z</start><end>2026-12-26T23:00Z</end>"
    "</timeInterval><resolution>PT60M</resolution><Point><position>1</position>"
    f"<price.amount>{1000 / 7.5}</price.amount></Point></Period></TimeSeries>"
    "</Publication_MarketDocument>"
)
NOW = prices(60, days=1)["prices"][10]
NO_DATE = {**NOW, "date": "no date"}
NO_TRANSMISSION = {**NOW, "details": {**NOW["details"], "transmission": {}}}


def serve(api: AiohttpClientMocker, changes: Optional[Dict[str, Any]] = None) -> None:
    """Answer the requests from now on. The spot price is the same in EUR."""
    nordpool = [
        {"deliveryStart": item["date"], "entryPerArea": {"DK1": 1000 / 7.5}}
        for item in prices(15, days=4)["prices"]
    ]
    suppliers = [
        {"id": "west_net", "priceArea": "DK1"},
        {"id": "east_net", "priceArea": "DK2"},
    ]
    answers = {
        SUPPLIERS: {"json": suppliers},
        TARIFFS: {"json": prices(60, days=3)},
        f"{PRICES}&supplierId=unknown_net": {"status": 400},
        PRICES: {"json": prices(15, days=4)},
        Network.URLs.NORDPOOL: {"json": {"multiAreaEntries": nordpool}},
        Network.URLs.ENTSOE: {"text": ENTSOE},
        **(changes or {}),
    }
    api.clear_requests()
    for url, reply in answers.items():
        api.get(url, **reply)


def warnings(caplog: pytest.LogCaptureFixture) -> List[str]:
    """Read the warnings and errors of the integration so far."""
    records = [r for r in caplog.records if r.name.startswith("custom_components")]
    return [r.getMessage() for r in records if r.levelno >= logging.WARNING]


def requests(api: AiohttpClientMocker, text: str) -> int:
    """Count the requests with this text in the address."""
    return sum(text in str(url) for _, url, _, _ in api.mock_calls)


@pytest.fixture
def clock() -> Generator[TickingDateTimeFactory]:
    """Start at 10:35 in Denmark."""
    with freeze_time("2026-12-23T09:35:00Z", tick=True) as clock:
        yield clock


@pytest.fixture
def api(
    aioclient_mock: AiohttpClientMocker, clock: TickingDateTimeFactory
) -> Generator[AiohttpClientMocker]:
    """Provide the answers of the providers and an exchange rate."""
    serve(aioclient_mock)
    rates = {Currency.EUR: 1, Currency.DKK: 7.5}
    service = AsyncMock(get_rates=AsyncMock(return_value=rates))
    with (
        patch.object(
            unified_price_manager, "get_exchange_service", return_value=service
        ),
        patch.dict(unified_price_manager._LAST_FETCH_TIME, clear=True),
    ):
        yield aioclient_mock


def manager(
    hass: HomeAssistant, changes: Optional[Dict[str, Any]] = None
) -> unified_price_manager.UnifiedPriceManager:
    """Provide the price manager of an entry for DK1."""
    config = {
        Config.SOURCE_PRIORITY: SOURCES,
        Config.CONF_STROMLIGNING_SUPPLIER: "west_net",
        Config.VAT: 0.25,
        Config.ADDITIONAL_TARIFF: 0.5,
        Config.ENERGY_TAX: 0.1,
        Config.DISPLAY_UNIT: DisplayUnit.DECIMAL,
        **(changes or {}),
    }
    return unified_price_manager.UnifiedPriceManager(hass, "DK1", Currency.DKK, config)


@pytest.mark.parametrize(
    "changes,source",
    [({}, Source.NORDPOOL), ({Network.URLs.NORDPOOL: {"status": 404}}, SOURCES[1])],
)
@pytest.mark.parametrize("unit,factor", [("decimal", 1), ("cents", 100)])
async def test_same_price_after_a_fallback(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    changes: Dict[str, Any],
    source: str,
    unit: str,
    factor: int,
) -> None:
    """The tariffs replace the user's own, whichever source has the spot price."""
    serve(api, changes)
    price_manager = manager(hass, {Config.DISPLAY_UNIT: unit})
    data = await price_manager.fetch_data()
    assert data.source == source
    assert data.current_price == pytest.approx(WITH_TARIFFS[0] * factor)
    assert data.today_raw_prices["10:45"] == pytest.approx(factor)
    tomorrow = data.tomorrow_interval_prices["10:45"]
    assert tomorrow == pytest.approx(WITH_TARIFFS[1] * factor)
    assert (await price_manager.fetch_data()).using_cached_data


async def test_refused_price_request_is_no_warning(
    hass: HomeAssistant, api: AiohttpClientMocker, caplog: pytest.LogCaptureFixture
) -> None:
    """Strømligning allows 15 requests in 15 minutes. The next source steps in."""
    serve(api, {PRICES: {"status": 429}})
    data = await manager(hass, {Config.SOURCE_PRIORITY: SOURCES[::-1]}).fetch_data()
    assert data.source == Source.NORDPOOL
    assert not warnings(caplog)


@pytest.mark.parametrize(
    "supplier,changes,tries,reason",
    [
        ("unknown_net", {}, 1, "no supplier 'unknown_net'"),
        ("east_net", {}, 1, "no supplier 'east_net'"),
        ("west_net", {SUPPLIERS: {"status": 404, "text": "Gone"}}, 3, "Gone"),
        ("west_net", {SUPPLIERS: {"json": [{}]}}, 3, "[{}]"),
        ("west_net", {TARIFFS: {"status": 429, "text": "Later"}}, 3, "Later"),
        ("west_net", {TARIFFS: {"json": {"prices": [{}]}}}, 3, "[{}]"),
        ("west_net", {TARIFFS: {"json": {"prices": []}}}, 3, "[]"),
        ("west_net", {TARIFFS: {"json": {"prices": [NO_DATE]}}}, 3, "no date"),
        ("west_net", {TARIFFS: {"json": {"prices": [NO_TRANSMISSION]}}}, 3, "{}"),
    ],
)
async def test_prices_do_without_the_tariffs(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    clock: TickingDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    supplier: str,
    changes: Dict[str, Any],
    tries: int,
    reason: str,
) -> None:
    """The user's own tariff counts then, and the log says why once."""
    serve(api, changes)
    price_manager = manager(
        hass,
        {
            Config.CONF_STROMLIGNING_SUPPLIER: supplier,
            Config.SOURCE_PRIORITY: [Source.STROMLIGNING],
        },
    )
    for tried in range(1, 5):
        data = await price_manager.fetch_data()
        assert data.current_price == pytest.approx(WITH_OWN_TARIFF)
        assert len(warnings(caplog)) == (tried >= tries)
        clock.tick(timedelta(minutes=6))
    assert reason in warnings(caplog)[0]


@pytest.mark.parametrize(
    "changes",
    [
        {
            Config.CONF_STROMLIGNING_SUPPLIER: "",
            Config.SOURCE_PRIORITY: [Source.STROMLIGNING],
        },
        {Config.SOURCE_PRIORITY: [Source.NORDPOOL]},
    ],
)
async def test_no_tariffs_unless_asked_for(
    hass: HomeAssistant, api: AiohttpClientMocker, changes: Dict[str, Any]
) -> None:
    """It takes a supplier ID and Strømligning among the sources."""
    data = await manager(hass, changes).fetch_data()
    assert data.current_price == pytest.approx(WITH_OWN_TARIFF)
    assert not requests(api, "supplier")


@pytest.mark.parametrize(
    "source,first,wait,price",
    [
        (Source.NORDPOOL, {"status": 404}, timedelta(minutes=2), WITH_TARIFFS[0]),
        (Source.ENTSOE, {"status": 404}, timedelta(minutes=2), WITH_TARIFFS[0]),
        (Source.NORDPOOL, {"status": 404}, timedelta(days=1), WITH_TARIFFS[1]),
        # The forecast is missing, so the first answer ends at midnight
        (
            Source.NORDPOOL,
            {"json": prices(60, days=1)},
            timedelta(hours=13, minutes=30),
            1.34 * 1.25,
        ),
    ],
)
async def test_late_tariffs_reach_the_cached_prices(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    clock: TickingDateTimeFactory,
    source: str,
    first: Dict[str, Any],
    wait: timedelta,
    price: float,
) -> None:
    """Also when these were tomorrow's prices until now."""
    serve(api, {TARIFFS: first})
    sources = {Config.SOURCE_PRIORITY: [source, Source.STROMLIGNING]}
    price_manager = manager(hass, {**sources, Config.API_KEY: "key"})
    assert (await price_manager.fetch_data()).source == source

    serve(api)
    clock.tick(timedelta(minutes=4))
    await price_manager.fetch_data()
    assert not requests(api, "stromligning")
    clock.tick(wait)
    data = await price_manager.fetch_data()
    assert data.current_price == pytest.approx(price)


async def test_tariffs_are_renewed_once_a_day(
    hass: HomeAssistant, api: AiohttpClientMocker, clock: TickingDateTimeFactory
) -> None:
    """New ones reach the cached prices at once. Here they are for 10:00 only."""
    price_manager = manager(hass)
    await price_manager.fetch_data()

    renewal = prices(60, days=3, system_tariff=0.15)["prices"][34:35]
    serve(api, {TARIFFS: {"json": {"prices": renewal}}})
    clock.tick(timedelta(hours=23, minutes=55))
    await price_manager.fetch_data()
    assert not requests(api, "supplier")
    clock.tick(timedelta(minutes=6))
    data = await price_manager.fetch_data()
    assert data.current_price == pytest.approx(WITH_TARIFFS[1] + 0.1 * 1.25)
    assert data.today_interval_prices["09:45"] == pytest.approx(1.43 * 1.25)
    assert data.today_interval_prices["11:00"] == pytest.approx(1.45 * 1.25)
    assert (requests(api, "suppliers"), requests(api, "supplierId")) == (0, 1)

    # Old ones do not pile up
    serve(api)
    clock.tick(timedelta(days=1, minutes=1))
    await price_manager.fetch_data()
    assert min(price_manager._data_processor.tariffs) == "2026-12-23T09:45:00+00:00"


async def test_one_warning_for_each_loss(
    hass: HomeAssistant,
    api: AiohttpClientMocker,
    clock: TickingDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed renewal is no loss while the known tariffs last."""
    items = prices(60, days=4)["prices"]
    first_day, no_10_oclock, fourth_day = (
        {TARIFFS: {"json": {"prices": part}}}
        for part in (items[:24], items[:34] + items[35:72], items[72:])
    )
    failure = {TARIFFS: {"status": 404}}
    price_manager = manager(hass)
    for start, updates, changes, price, count in (
        ("2026-12-23T22:41:50Z", 3, failure, WITH_OWN_TARIFF, 1),
        # These tariffs last for ten seconds
        ("2026-12-23T22:59:50Z", 1, first_day, 1.33 * 1.25, 1),
        ("2026-12-23T23:05:50Z", 3, failure, WITH_OWN_TARIFF, 2),
        ("2026-12-24T08:40:00Z", 1, no_10_oclock, 1.43 * 1.25, 2),
        ("2026-12-24T09:40:00Z", 3, failure, WITH_OWN_TARIFF, 3),
        ("2026-12-24T10:04:00Z", 3, failure, 1.45 * 1.25, 3),
        ("2026-12-25T22:59:50Z", 1, fourth_day, WITH_TARIFFS[2], 3),
        ("2026-12-25T23:05:50Z", 2, failure, WITH_OWN_TARIFF, 3),
        ("2026-12-25T23:17:50Z", 1, failure, WITH_OWN_TARIFF, 4),
    ):
        serve(api, changes)
        clock.move_to(start)
        for _ in range(updates):
            data = await price_manager.fetch_data()
            assert data.current_price == pytest.approx(price)
            clock.tick(timedelta(minutes=6))
        assert len(warnings(caplog)) == count


async def test_overlapping_updates_at_midnight(
    hass: HomeAssistant, api: AiohttpClientMocker, clock: TickingDateTimeFactory
) -> None:
    """One of them asks for the tariffs. The other one calculates without them."""
    await hass.config.async_set_time_zone("Europe/Copenhagen")
    clock.move_to("2026-12-23T22:59:45Z")
    asked, answer = asyncio.Event(), asyncio.Event()

    async def list_later(method: str, url: URL, _: Any) -> AiohttpClientMockResponse:
        asked.set()
        await answer.wait()
        suppliers = [{"id": "west_net", "priceArea": "DK1"}]
        return AiohttpClientMockResponse(method, url, json=suppliers)

    async def rates_later(*_: Any) -> Dict[str, float]:
        get_rates.side_effect = None
        answer.set()
        assert (await first).current_price == pytest.approx(1.33 * 1.25)
        return get_rates.return_value

    serve(api, {SUPPLIERS: {"side_effect": list_later}})
    price_manager = manager(hass)
    first = asyncio.create_task(price_manager.fetch_data())
    while not (asked.is_set() or first.done()):
        await asyncio.sleep(0)
    get_rates = price_manager._exchange_service.get_rates
    get_rates.side_effect = rates_later
    data = await price_manager.fetch_data(force=True)
    assert data.current_price == pytest.approx(WITH_OWN_TARIFF)
    clock.tick(timedelta(seconds=30))
    data = await price_manager.fetch_data()
    assert data.current_price == pytest.approx(1.34 * 1.25)
    assert (requests(api, "suppliers"), requests(api, "supplierId")) == (1, 1)


FORM_CASES = [
    ({Config.CONF_STROMLIGNING_SUPPLIER: "west_net"}, {}, True),
    ({Config.CONF_STROMLIGNING_SUPPLIER: "west_net"}, {"status": 404}, True),
    ({Config.CONF_STROMLIGNING_SUPPLIER: "unknown_net"}, {}, False),
    ({Config.CONF_STROMLIGNING_SUPPLIER: "east_net"}, {}, False),
    ({}, {}, True),
]
ERROR = {Config.CONF_STROMLIGNING_SUPPLIER: "invalid_supplier_id"}


def shown_supplier(form: Dict[str, Any]) -> Optional[str]:
    """Read the ID that the field of a form shows."""
    return get_schema_suggested_value(
        form["data_schema"].schema, Config.CONF_STROMLIGNING_SUPPLIER
    )


@pytest.mark.parametrize("user_input,changes,valid", FORM_CASES)
async def test_supplier_in_the_setup(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    api: AiohttpClientMocker,
    user_input: Dict[str, str],
    changes: Dict[str, Any],
    valid: bool,
) -> None:
    """The ID is optional, and one that Strømligning does not have is refused."""
    if changes:
        serve(api, {SUPPLIERS: changes})
    flow = hass.config_entries.flow
    with patch("custom_components.ge_spot.async_setup", return_value=False):
        form = await flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}, data={Config.AREA: "DK1"}
        )
        flow_id = form["flow_id"]
        await flow.async_configure(flow_id, {Config.SOURCE_PRIORITY: SOURCES})
        result = await flow.async_configure(flow_id, user_input)
    if valid:
        assert user_input.items() <= result["data"].items()
    else:
        assert result["errors"] == ERROR
        assert shown_supplier(result) == user_input[Config.CONF_STROMLIGNING_SUPPLIER]


@pytest.mark.parametrize("user_input,changes,valid", FORM_CASES)
async def test_supplier_in_the_options(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    api: AiohttpClientMocker,
    user_input: Dict[str, str],
    changes: Dict[str, Any],
    valid: bool,
) -> None:
    """A cleared field, which the frontend leaves out, removes the ID."""
    if changes:
        serve(api, {SUPPLIERS: changes})
    saved = {Config.CONF_STROMLIGNING_SUPPLIER: "old_net"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={Config.AREA: "DK1", Config.SOURCE_PRIORITY: SOURCES, **saved},
    )
    entry.add_to_hass(hass)
    options = hass.config_entries.options
    with patch.dict(hass.data, {DOMAIN: {}}):
        form = await options.async_init(entry.entry_id)
        assert shown_supplier(form) == "old_net"
        result = await options.async_configure(form["flow_id"], user_input)
    if valid:
        cleared = {Config.CONF_STROMLIGNING_SUPPLIER: ""}
        assert (cleared | user_input).items() <= entry.data.items()
    else:
        assert result["errors"] == ERROR
        assert shown_supplier(result) == user_input[Config.CONF_STROMLIGNING_SUPPLIER]
        assert saved.items() <= entry.data.items()
