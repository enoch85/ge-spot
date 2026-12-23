"""Validation functions for config flow."""

import logging
from typing import Dict, List, Optional

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..api.stromligning import validate_supplier
from ..const.areas import AreaMapping
from ..const.config import Config
from ..const.errors import PriceFetchError
from ..const.sources import Source

_LOGGER = logging.getLogger(__name__)


def validate_area_sources(area: str, available_sources: List[str]) -> Dict[str, str]:
    """Validate that area has at least one working source.

    Args:
        area: Area code
        available_sources: List of available sources for this area

    Returns:
        Dictionary of errors (empty if valid)
    """
    errors = {}

    if not available_sources:
        errors["area"] = "no_sources_available"
        _LOGGER.error(f"Area {area} has no available sources")
        return errors

    # Check for areas with only ENTSOE that don't have EIC codes
    if len(available_sources) == 1 and Source.ENTSOE in available_sources:
        if area not in AreaMapping.ENTSOE_MAPPING:
            errors["area"] = "entsoe_no_eic_code"
            _LOGGER.error(
                f"Area {area} only has ENTSOE available but no EIC code mapping. "
                f"This area cannot be configured."
            )

    return errors


async def validate_stromligning_supplier(
    hass: HomeAssistant, supplier: Optional[str], area: str
) -> Dict[str, str]:
    """Validate that Strømligning has the supplier in this area, if one is given.

    Args:
        hass: Home Assistant instance
        supplier: Supplier ID from the form
        area: Area code

    Returns:
        Dictionary of errors
    """
    session = async_get_clientsession(hass)
    try:
        if supplier and not await validate_supplier(supplier, area, session):
            return {Config.CONF_STROMLIGNING_SUPPLIER: "invalid_supplier_id"}
    except PriceFetchError as e:
        # Every ID is checked again before its tariffs are used
        _LOGGER.debug("Supplier ID accepted without a check, %s", e)
    return {}
