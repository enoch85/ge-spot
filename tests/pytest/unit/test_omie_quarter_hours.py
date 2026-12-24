"""OMIE publishes quarter hours in Madrid time, for Spain and for Portugal."""

from datetime import datetime, timedelta
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.ge_spot.api.omie import OmieAPI
from custom_components.ge_spot.api.parsers.omie_parser import OmieParser


def omie_file(day: str, columns: int) -> str:
    """Column n costs n,25 in Spain and 100 more in Portugal."""
    names = "".join(f"H{n // 4 + 1}Q{n % 4 + 1};" for n in range(columns))
    spain = "".join(f"{n:6},25;" for n in range(columns))
    portugal = "".join(f"{100 + n:6},25;" for n in range(columns))
    return (
        f"OMIE - Mercado de electricidad;Fecha Emisión: 01/01/2026 - 13:16;;{day};"
        "Precio del mercado diario (EUR/MWh);;;;\n\n"
        f";{names}\n"
        f"Precio marginal en el sistema español (EUR/MWh);{spain}\n"
        f"Precio marginal en el sistema portugués (EUR/MWh);{portugal}\n"
    )


async def fetch_prices(
    area: str, now: str, columns: int = 96, file_encoding: str = "utf-8"
) -> Dict[str, float]:
    """Return the prices by UTC start that a fetch at this moment gives."""

    async def response(url: str, *, encoding: str, **kwargs: Any) -> str:
        day = "/".join(url.removesuffix(".TXT").split("_")[-3:])
        return omie_file(day, columns).encode(file_encoding).decode(encoding)

    client = MagicMock(fetch=AsyncMock(side_effect=response))
    with patch("custom_components.ge_spot.api.omie.ApiClient", return_value=client):
        data = await OmieAPI(config={"area": area}).fetch_raw_data(
            area, session=MagicMock(), reference_time=datetime.fromisoformat(now)
        )
    return OmieParser().parse(data)["interval_raw"]


@pytest.mark.parametrize("file_encoding", ["iso-8859-1", "utf-8"])
@pytest.mark.parametrize("area,first_price", [("ES", 0.25), ("PT", 100.25)])
@pytest.mark.parametrize(
    "now,midnight,columns",
    [
        ("2026-12-23T11:00+00:00", "2026-12-22T23:00+00:00", 96),
        ("2026-03-29T11:00+00:00", "2026-03-28T23:00+00:00", 92),
        ("2026-10-25T11:00+00:00", "2026-10-24T22:00+00:00", 100),
    ],
)
async def test_every_column_is_a_quarter_hour_from_midnight_in_madrid(
    now: str,
    midnight: str,
    columns: int,
    area: str,
    first_price: float,
    file_encoding: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every quarter hour has its own price, also when the clocks change."""
    start = datetime.fromisoformat(midnight)
    assert await fetch_prices(area, now, columns, file_encoding) == {
        (start + timedelta(minutes=15 * n)).isoformat(): first_price + n
        for n in range(columns)
    }
    assert "WARNING" not in caplog.text


@pytest.mark.parametrize("area", ["ES", "PT"])
async def test_current_price_exists_around_midnight(area: str) -> None:
    """00:30 in Madrid is still 23:30 the day before in Lisbon and in UTC."""
    now = "2026-12-22T23:30:00+00:00"
    assert now in await fetch_prices(area, now)
