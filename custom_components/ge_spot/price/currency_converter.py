"""Currency conversion utilities."""

import logging
from typing import Dict, Optional, Tuple

from ..const.currencies import CurrencyInfo
from ..const.energy import EnergyUnit
from ..const.display import DisplayUnit
from ..utils.exchange_service import ExchangeRateService
from ..utils.unit_conversion import convert_energy_price

_LOGGER = logging.getLogger(__name__)


class CurrencyConverter:
    """Handles currency conversion, unit conversion, and VAT application."""

    def __init__(
        self,
        exchange_service: ExchangeRateService,
        target_currency: str,
        display_unit: str,  # e.g. 'kWh' or 'MWh' or 'cents'
        include_vat: bool,
        vat_rate: float,  # VAT rate as a decimal (e.g. 0.25 for 25%)
        additional_tariff: float = 0.0,  # Additional tariff/fees per kWh
        energy_tax: float = 0.0,  # Fixed energy tax per kWh
        import_multiplier: float = 1.0,  # Multiplier applied to spot price
    ):
        """Initialize the CurrencyConverter."""
        self._exchange_service = exchange_service
        self.target_currency = target_currency
        self.display_unit = display_unit
        self.include_vat = include_vat
        self.vat_rate = vat_rate
        self.additional_tariff = additional_tariff
        self.energy_tax = energy_tax
        self.import_multiplier = import_multiplier
        # Use cents display format when explicitly set to DisplayUnit.CENTS
        self.use_subunit = display_unit == DisplayUnit.CENTS
        _LOGGER.debug(
            "CurrencyConverter initialized with display_unit=%s, use_subunit=%s",
            display_unit,
            self.use_subunit,
        )

    async def convert_interval_prices(
        self,
        interval_prices: Dict[str, float],  # Prices in source currency/unit
        source_currency: str,
        source_unit: str = EnergyUnit.MWH,  # Assume MWh default if not specified
        tariffs: Optional[Dict[str, float]] = None,
    ) -> Tuple[Dict[str, float], Dict[str, float], Optional[float], Optional[str]]:
        """Converts interval prices to target currency and display unit.

        Args:
            interval_prices: Dict of {'HH:MM': price} in source currency/unit.
            source_currency: Currency code of source prices (e.g. 'EUR').
            source_unit: Energy unit of source prices (e.g. 'MWh').
            tariffs: Dict of {'HH:MM': tariffs and tax} in the target currency and
                display unit. They replace the configured tariff and tax.

        Returns:
            Tuple containing:
            - Dict of converted prices {'HH:MM': price} (with VAT/taxes).
            - Dict of raw prices {'HH:MM': price} (currency + unit only).
            - Exchange rate used (None if no conversion needed).
            - Timestamp of exchange rate used.
        """
        if not interval_prices:
            return {}, {}, None, None

        _LOGGER.debug(
            "Converting %d prices from %s/%s to %s/%s "
            "(Import multiplier: %.4f, VAT included: %s, Rate: %.2f%%, "
            "Additional tariff: %.4f, Energy tax: %.4f, Use Subunit/Cents: %s)",
            len(interval_prices),
            source_currency,
            source_unit,
            self.target_currency,
            f"{'cents' if self.use_subunit else 'units'} per {EnergyUnit.KWH}",
            self.import_multiplier,
            self.include_vat,
            self.vat_rate * 100,
            self.additional_tariff,
            self.energy_tax,
            self.use_subunit,
        )

        tariffs = tariffs or {}
        converted_prices = {}
        raw_prices = {}  # Store raw prices (currency + unit converted, no VAT/taxes)
        exchange_rate = None
        rate_timestamp = None

        # Determine if currency conversion is needed
        needs_currency_conversion = source_currency != self.target_currency

        if needs_currency_conversion:
            try:
                # Initialize rates if needed
                rates = await self._exchange_service.get_rates()

                # Ensure both currencies exist in the rates dictionary
                if source_currency in rates and self.target_currency in rates:
                    # Calculate the exchange rate (source to target)
                    # ECB rates are EUR-based: 1 EUR = X Currency
                    # So we calculate: source_amount * (target_rate / source_rate)
                    source_rate = rates[source_currency]
                    target_rate = rates[self.target_currency]
                    exchange_rate = target_rate / source_rate

                    _LOGGER.debug(
                        "Using exchange rate %s -> %s: %.6f",
                        source_currency,
                        self.target_currency,
                        exchange_rate,
                    )

                    # Use current timestamp for rate information
                    rate_timestamp = self._exchange_service.last_update
                else:
                    _LOGGER.error(
                        "Could not retrieve exchange rate for %s -> %s. "
                        "Cannot convert currency.",
                        source_currency,
                        self.target_currency,
                    )
                    return {}, {}, None, None
            except Exception as e:
                _LOGGER.error("Error getting exchange rate: %s", e, exc_info=True)
                return {}, {}, None, None
        else:
            _LOGGER.debug(
                "Source and target currency (%s) are the same. "
                "No exchange rate needed.",
                source_currency,
            )

        # Determine display unit multiplier (e.g. cents/øre if requested)
        display_unit_multiplier = (
            CurrencyInfo.SUBUNIT_MULTIPLIER[self.target_currency]
            if self.use_subunit
            else 1
        )

        for interval_key, price in interval_prices.items():
            if price is None:
                converted_prices[interval_key] = None
                raw_prices[interval_key] = None
                continue

            try:
                # Handle price if it's a dictionary (e.g. {'price': 8.06})
                if isinstance(price, dict) and "price" in price:
                    price = price["price"]

                # Apply currency conversion if needed
                converted_value = price
                if needs_currency_conversion and exchange_rate is not None:
                    converted_value = price * exchange_rate

                # RAW price (currency + unit conversion, NO VAT/taxes/tariffs)
                raw_price = convert_energy_price(
                    price=converted_value,
                    source_unit=source_unit,
                    target_unit=EnergyUnit.KWH,
                    vat_rate=0.0,  # No VAT for raw price
                    display_unit_multiplier=display_unit_multiplier,
                    additional_tariff=0.0,  # No tariff for raw price
                    energy_tax=0.0,  # No tax for raw price
                    tariff_in_subunit=False,
                    import_multiplier=1.0,  # No multiplier for raw price
                )
                raw_prices[interval_key] = raw_price

                # Calculate FINAL price (with VAT, taxes, tariffs, multiplier)
                converted_price = convert_energy_price(
                    price=converted_value,
                    source_unit=source_unit,
                    target_unit=EnergyUnit.KWH,
                    vat_rate=self.vat_rate if self.include_vat else 0.0,
                    display_unit_multiplier=display_unit_multiplier,
                    additional_tariff=tariffs.get(interval_key, self.additional_tariff),
                    energy_tax=0.0 if interval_key in tariffs else self.energy_tax,
                    tariff_in_subunit=self.use_subunit,  # Tariff matches display format
                    import_multiplier=self.import_multiplier,
                )
                converted_prices[interval_key] = converted_price

            except Exception as e:
                _LOGGER.error(
                    "Error converting price for interval %s (Value: %s): %s",
                    interval_key,
                    price,
                    e,
                    exc_info=True,
                )
                converted_prices[interval_key] = (
                    None  # Mark as None on conversion error
                )
                raw_prices[interval_key] = None

        _LOGGER.debug(
            "Conversion complete. Example converted price for first interval: %s",
            next(iter(converted_prices.items())) if converted_prices else "N/A",
        )

        return converted_prices, raw_prices, exchange_rate, rate_timestamp
