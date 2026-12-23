"""Setup and options ask ENTSO-E whether an API key works."""

import asyncio
from typing import Any, Dict, Generator, List
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.ge_spot.const import DOMAIN
from custom_components.ge_spot.const.config import Config
from custom_components.ge_spot.const.network import Network
from custom_components.ge_spot.const.sources import Source

KEY = {f"{Source.ENTSOE}_api_key": "example"}
SOURCES = {Config.SOURCE_PRIORITY: [Source.ENTSOE]}


async def never(*_: Any) -> None:
    """Wait for an answer that does not come."""
    await asyncio.Event().wait()


pytestmark = pytest.mark.usefixtures("enable_custom_integrations")
answers = pytest.mark.parametrize(
    "answer,accepted",
    [
        ({"status": 401}, False),
        ({"text": "<Publication_MarketDocument/>"}, True),
        ({"status": 503}, True),
        ({"side_effect": never}, True),
    ],
)


@pytest.fixture(autouse=True)
def entsoe(
    aioclient_mock: AiohttpClientMocker, answer: Dict[str, Any]
) -> Generator[None]:
    """Provide ENTSO-E's answer without waiting for it."""
    aioclient_mock.get(Network.URLs.ENTSOE, **answer)
    with (
        patch.object(Network.Defaults, "HTTP_TIMEOUT", 0.1),
        patch.object(Network.Defaults, "TRANSIENT_RETRY_DELAY_SECONDS", 0),
    ):
        yield


def asked_for(aioclient_mock: AiohttpClientMocker) -> List[str]:
    """Return the key of each request to ENTSO-E."""
    return [url.query["securityToken"] for _, url, *_ in aioclient_mock.mock_calls]


@answers
async def test_setup(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, accepted: bool
) -> None:
    """An outage of ENTSO-E does not stop the setup."""
    flow = hass.config_entries.flow
    with patch("custom_components.ge_spot.async_setup", return_value=False):
        form = await flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}, data={Config.AREA: "SE4"}
        )
        await flow.async_configure(form["flow_id"], SOURCES)
        result = await flow.async_configure(form["flow_id"], KEY)
    assert set(asked_for(aioclient_mock)) == {"example"}
    if accepted:
        assert result["data"][Config.API_KEY] == "example"
    else:
        assert result["errors"] == dict.fromkeys(KEY, "invalid_api_key")
        assert aioclient_mock.call_count == 1


@answers
async def test_options(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, accepted: bool
) -> None:
    """A rejected key does not replace the one that works."""
    data = {Config.AREA: "SE4", Config.API_KEY: "old", **SOURCES}
    entry = MockConfigEntry(domain=DOMAIN, data=data)
    entry.add_to_hass(hass)
    options = hass.config_entries.options
    with patch.dict(hass.data, {DOMAIN: {}}):
        form = await options.async_init(entry.entry_id)
        result = await options.async_configure(form["flow_id"], KEY)
    assert set(asked_for(aioclient_mock)) == {"example"}
    assert entry.data[Config.API_KEY] == ("example" if accepted else "old")
    if not accepted:
        assert result["errors"] == dict.fromkeys(KEY, "invalid_api_key")


@pytest.mark.parametrize("answer", [{"status": 401}])
@pytest.mark.parametrize("saved,other", [("old", ""), ("", "old"), ("", "")])
async def test_other_options(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, saved: str, other: str
) -> None:
    """Nobody typed a key, so a bad one of this or another entry is no obstacle."""
    entries = []
    for key in (saved, other):
        data = {Config.AREA: "SE4", **SOURCES, **({Config.API_KEY: key} if key else {})}
        entries.append(MockConfigEntry(domain=DOMAIN, data=data))
        entries[-1].add_to_hass(hass)
    options = hass.config_entries.options
    with patch.dict(hass.data, {DOMAIN: {}}):
        form = await options.async_init(entries[0].entry_id)
        shown = form["data_schema"]({Config.VAT: 25})
        result = await options.async_configure(form["flow_id"], shown)
    assert result["data"][Config.VAT] == 0.25
    assert entries[0].data.get(Config.API_KEY, "") == (saved or other)
    assert not asked_for(aioclient_mock)
