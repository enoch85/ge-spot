"""Regression test: ComEd must declare its source energy unit as kWh.

ComEd's real-time feed reports prices in cents/kWh (already per-kWh). The
adapter's ``fetch_raw_data`` result is what ``DataProcessor`` reads to decide
the source energy unit:

    source_unit = data.get("source_unit", EnergyUnit.MWH)

If ``source_unit`` is missing it defaults to MWh, and the downstream
MWh->kWh conversion divides every ComEd price by 1000. This test pins the
contract so the unit declaration cannot silently regress again.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun import freeze_time

from custom_components.ge_spot.api.comed import ComedAPI
from custom_components.ge_spot.api.parsers.comed_parser import ComedParser
from custom_components.ge_spot.const.api import ComEd
from custom_components.ge_spot.const.currencies import Currency
from custom_components.ge_spot.const.display import DisplayUnit
from custom_components.ge_spot.const.energy import EnergyUnit
from custom_components.ge_spot.price.currency_converter import CurrencyConverter


async def test_comed_fetch_raw_data_declares_kwh_source_unit():
    """fetch_raw_data must set source_unit=kWh so prices are not /1000."""
    api = ComedAPI()

    # Stub the parser so the test targets fetch_raw_data's result construction
    # (the fix site), not parser internals.
    fake_parser = MagicMock()
    fake_parser.parse.return_value = {"interval_raw": {"2026-06-26T12:00:00": 2.5}}
    fake_parser.extract_metadata.return_value = {
        "timezone": "America/Chicago",
        "currency": "cents",
    }

    # _fetch_data is mocked, so the injected session is never actually used;
    # it only needs to be non-None to satisfy the ApiClient session guard.
    with patch.object(
        api, "_fetch_data", AsyncMock(return_value=[{"price": "2.5"}])
    ), patch.object(api, "get_parser_for_area", return_value=fake_parser):
        result = await api.fetch_raw_data(area="5minutefeed", session=MagicMock())

    assert result, "fetch_raw_data returned empty result"
    assert result.get("source_unit") == EnergyUnit.KWH
    # Sanity: ComEd is reported in cents (per kWh), not MWh.
    assert result.get("currency") == "cents"


@pytest.mark.parametrize("minute", [0, 15, 30, 45])
def test_current_hour_average_is_available_in_each_quarter(minute):
    timestamp = datetime(2026, 10, 13, 16, minute + 5, tzinfo=timezone.utc)
    with freeze_time(timestamp):
        result = ComedParser().parse(
            {
                "endpoint": ComEd.CURRENT_HOUR_AVERAGE,
                "raw_data": [
                    {
                        "millisUTC": str(int(timestamp.timestamp() * 1000)),
                        "price": "3.1",
                    }
                ],
            }
        )
    key = timestamp.replace(minute=minute).isoformat()
    assert result["interval_raw"] == {key: 3.1}


@pytest.mark.parametrize(
    "currency,display_unit,expected",
    [
        (Currency.CENTS, DisplayUnit.CENTS, 2.0),
        (Currency.USD, DisplayUnit.DECIMAL, 2.0),
        (Currency.USD, DisplayUnit.CENTS, 150.5),
    ],
)
async def test_prices_in_cents_stay_in_cents(
    currency: str, display_unit: str, expected: float
) -> None:
    """ComEd's currency is the subunit already, for the price and the tariff."""
    converter = CurrencyConverter(
        MagicMock(), currency, display_unit, True, 0.0, additional_tariff=0.5
    )
    prices, _, _, _ = await converter.convert_interval_prices(
        {"12:00": 1.5}, currency, EnergyUnit.KWH
    )
    assert prices["12:00"] == pytest.approx(expected)
