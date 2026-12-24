"""Submitting the options saves every change and fetches the prices once."""

from typing import Any, AsyncGenerator, Dict
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ge_spot.const import DOMAIN
from custom_components.ge_spot.const.config import Config
from custom_components.ge_spot.const.sources import Source
from custom_components.ge_spot.const.time import TimezoneReference
from custom_components.ge_spot.coordinator.data_models import IntervalPriceData
from custom_components.ge_spot.coordinator.unified_price_manager import (
    UnifiedPriceManager,
)

VAT_AND_TIME = {
    Config.VAT: 25,
    Config.TIMEZONE_REFERENCE: TimezoneReference.HOME_ASSISTANT,
}


@pytest.fixture
def entry(hass: HomeAssistant, enable_custom_integrations: None) -> MockConfigEntry:
    """Provide an entry as the config flow creates it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={Config.AREA: "SE4", Config.SOURCE_PRIORITY: [Source.NORDPOOL]},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def fetch(
    hass: HomeAssistant, entry: MockConfigEntry
) -> AsyncGenerator[AsyncMock]:
    """Load the entry and count its price fetches from then on."""
    with (
        patch("custom_components.ge_spot.async_setup", return_value=True),
        patch.object(UnifiedPriceManager, "_schedule_health_check"),
        patch.object(
            UnifiedPriceManager,
            "fetch_data",
            AsyncMock(return_value=IntervalPriceData()),
        ) as fetch,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        fetch.reset_mock()
        yield fetch


async def submit(
    hass: HomeAssistant, entry: MockConfigEntry, changes: Dict[str, Any]
) -> ConfigFlowResult:
    """Submit the options form with these changes to what it shows."""
    form = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], dict(changes)
    )
    await hass.async_block_till_done()
    return result


@pytest.mark.parametrize("changes", [{Config.VAT: 25}, VAT_AND_TIME])
async def test_a_change_fetches_once(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    fetch: AsyncMock,
    changes: Dict[str, Any],
) -> None:
    """No fetch with the old settings and no second reload."""
    await submit(hass, entry, changes)
    assert entry.options[Config.VAT] == 0.25
    fetch.assert_awaited_once_with()


async def test_clearing_the_cache_keeps_the_other_changes(
    hass: HomeAssistant, entry: MockConfigEntry, fetch: AsyncMock
) -> None:
    """The form reports the cleared cache and shows the saved values."""
    result = await submit(hass, entry, {**VAT_AND_TIME, "clear_cache": True})
    assert result["errors"] == {"base": "cache_cleared"}
    assert VAT_AND_TIME.items() <= result["data_schema"]({}).items()
    assert entry.options[Config.VAT] == 0.25
    assert entry.data[Config.TIMEZONE_REFERENCE] == TimezoneReference.HOME_ASSISTANT
    fetch.assert_awaited_once_with()


async def test_clearing_the_cache_alone_fetches_again(
    hass: HomeAssistant, entry: MockConfigEntry, fetch: AsyncMock
) -> None:
    """Without a change there is no reload, so the cache is cleared directly."""
    await submit(hass, entry, {})
    fetch.reset_mock()
    result = await submit(hass, entry, {"clear_cache": True})
    assert result["errors"] == {"base": "cache_cleared"}
    fetch.assert_awaited_once_with(force=True)


@pytest.mark.parametrize("vat", [10, 25])
async def test_submitting_again_during_the_reload(
    hass: HomeAssistant, entry: MockConfigEntry, fetch: AsyncMock, vat: int
) -> None:
    """A second change is applied too, and clearing the cache again succeeds."""
    options = hass.config_entries.options
    results = []

    async def submit_again() -> IntervalPriceData:
        fetch.side_effect = None
        form = await options.async_init(entry.entry_id)
        changes = {Config.VAT: vat, "clear_cache": True}
        results.append(await options.async_configure(form["flow_id"], changes))
        return IntervalPriceData()

    fetch.side_effect = submit_again
    await submit(hass, entry, {Config.VAT: 10, "clear_cache": True})
    assert results[0]["errors"] == {"base": "cache_cleared"}
    assert hass.data[DOMAIN][entry.entry_id].price_manager.vat_rate == vat / 100
