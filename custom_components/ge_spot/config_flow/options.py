"""Options flow for GE-Spot integration."""

import logging
import voluptuous as vol

from homeassistant.config_entries import OptionsFlow, ConfigEntry
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..const import DOMAIN
from ..const.config import Config
from ..const.sources import Source
from ..const.defaults import Defaults
from ..const.time import TimezoneReference
from ..api import get_sources_for_region
from ..api import entsoe
from .schemas import get_options_schema, get_default_values
from .validators import validate_stromligning_supplier

_LOGGER = logging.getLogger(__name__)


class GSpotOptionsFlow(OptionsFlow):
    """Handle GE-Spot options."""

    def __init__(self, config_entry: ConfigEntry):
        """Initialize options flow."""
        self.entry_id = config_entry.entry_id
        self._data = dict(config_entry.data)
        self._options = dict(config_entry.options)
        self._area = self._data.get(Config.AREA)
        self._errors = {}

        try:
            self._supported_sources = (
                get_sources_for_region(self._area) if self._area else []
            )
        except Exception as e:
            _LOGGER.error(f"Error getting sources for {self._area}: {e}")
            self._supported_sources = []

    async def async_step_init(self, user_input=None) -> FlowResult:
        """Manage the options."""
        self._errors = {}

        if user_input is not None:
            self._errors = await validate_stromligning_supplier(
                self.hass, user_input.get(Config.CONF_STROMLIGNING_SUPPLIER), self._area
            )
            if self._errors:
                return await self._show_form(user_input)

            try:
                # Handle API key updates if present in user input
                if f"{Source.ENTSOE}_api_key" in user_input:
                    # It is saved in entry.data, not in the options
                    api_key = user_input.pop(f"{Source.ENTSOE}_api_key")
                    if not api_key:
                        # Keep the known key, which can be the one of another entry
                        api_key = await self._find_existing_api_key(Source.ENTSOE)
                    elif api_key != self._data.get(Config.API_KEY):
                        valid_key = await entsoe.validate_api_key(
                            api_key, self._area, async_get_clientsession(self.hass)
                        )
                        if not valid_key:
                            self._errors[f"{Source.ENTSOE}_api_key"] = "invalid_api_key"
                            return await self._show_form()
                    if api_key:
                        self._data[Config.API_KEY] = api_key

                # Convert VAT from percentage to decimal if present
                if Config.VAT in user_input:
                    user_input[Config.VAT] = user_input[Config.VAT] / 100

                # Convert Export VAT from percentage to decimal if present
                if Config.EXPORT_VAT in user_input:
                    user_input[Config.EXPORT_VAT] = user_input[Config.EXPORT_VAT] / 100

                # Handle source priority, timezone reference, and Stromlinging supplier updates if present
                # ALWAYS update entry.data to ensure API key and other data fields are persisted
                updated_data = dict(self._data)

                if Config.SOURCE_PRIORITY in user_input:
                    updated_data[Config.SOURCE_PRIORITY] = user_input[
                        Config.SOURCE_PRIORITY
                    ]
                    user_input.pop(Config.SOURCE_PRIORITY)

                if Config.TIMEZONE_REFERENCE in user_input:
                    _LOGGER.debug(
                        f"Saving timezone reference setting: {user_input[Config.TIMEZONE_REFERENCE]}"
                    )
                    updated_data[Config.TIMEZONE_REFERENCE] = user_input[
                        Config.TIMEZONE_REFERENCE
                    ]
                    # Keep in options as well

                # Handle Stromligning supplier update
                if Config.CONF_STROMLIGNING_SUPPLIER in user_input:
                    supplier_value = user_input[Config.CONF_STROMLIGNING_SUPPLIER]
                    _LOGGER.debug(f"Saving Stromligning supplier: {supplier_value}")
                    updated_data[Config.CONF_STROMLIGNING_SUPPLIER] = supplier_value
                    # Remove from options dict before saving options
                    user_input.pop(Config.CONF_STROMLIGNING_SUPPLIER)

                # Saved together, data and options cause a single reload. It fetches
                # the prices again, because they are only cached in memory.
                clear_cache = user_input.pop("clear_cache", False)
                entry = self.hass.config_entries.async_get_entry(self.entry_id)
                reloading = self.hass.config_entries.async_update_entry(
                    entry, data=updated_data, options=user_input
                )
                _LOGGER.debug(
                    f"Updated entry.data with keys: {list(updated_data.keys())}, api_key present: {Config.API_KEY in updated_data}"
                )

                if clear_cache:
                    self._data, self._options = updated_data, user_input
                    # Gone while the entry reloads, which fetches again anyway
                    coordinator = self.hass.data[DOMAIN].get(self.entry_id)
                    try:
                        if coordinator and not reloading:
                            await coordinator.clear_cache()
                        self._errors["base"] = "cache_cleared"
                    except Exception as e:
                        _LOGGER.error(f"Error clearing cache: {e}")
                        self._errors["base"] = "cache_clear_failed"
                    return await self._show_form()

                return self.async_create_entry(title="", data=user_input)
            except Exception as e:
                _LOGGER.error(f"Error in options flow init step: {e}")
                self._errors["base"] = "unknown"
                return await self._show_form()

        return await self._show_form()

    async def _show_form(self, user_input=None):
        """Show the options form."""
        try:
            # Get default values from existing data
            defaults = get_default_values(self._options, self._data)
            _LOGGER.debug(f"Defaults for options form: {defaults}")

            # Build schema for options form, passing the area
            schema = get_options_schema(defaults, self._supported_sources, self._area)
            _LOGGER.debug("Successfully created options schema")

            # Show options form
            return self.async_show_form(
                step_id="init",
                data_schema=self.add_suggested_values_to_schema(schema, user_input),
                errors=self._errors,
                description_placeholders={
                    "data_description": "data_description",
                    "stromligning_docs_url": "https://github.com/enoch85/ge-spot/blob/main/docs/stromligning.md",
                },
            )
        except Exception as e:
            _LOGGER.error(f"Failed to create options form: {e}", exc_info=True)
            self._errors["base"] = "unknown"

            # Provide a fallback schema if needed
            return self.async_show_form(
                step_id="init",
                data_schema=vol.Schema(
                    {
                        vol.Optional(Config.VAT, default=0): vol.All(
                            vol.Coerce(float), vol.Range(min=0, max=100)
                        ),
                        vol.Optional(
                            Config.TIMEZONE_REFERENCE,
                            default=Defaults.TIMEZONE_REFERENCE,
                        ): vol.In(
                            {
                                TimezoneReference.HOME_ASSISTANT: TimezoneReference.OPTIONS[
                                    TimezoneReference.HOME_ASSISTANT
                                ],
                                TimezoneReference.LOCAL_AREA: TimezoneReference.OPTIONS[
                                    TimezoneReference.LOCAL_AREA
                                ],
                            }
                        ),
                    }
                ),
                errors=self._errors,
                description_placeholders={
                    "data_description": "data_description",
                    "stromligning_docs_url": "https://github.com/enoch85/ge-spot/blob/main/docs/stromligning.md",
                },
            )

    async def _find_existing_api_key(self, source_type):
        """Find existing API key in this or other config entries."""
        # First check the current entry's data
        if Config.API_KEY in self._data and self._data.get(Config.API_KEY):
            return self._data.get(Config.API_KEY)

        # Then check other entries
        existing_entries = self.hass.config_entries.async_entries(DOMAIN)
        for entry in existing_entries:
            if entry.entry_id == self.entry_id:
                continue  # Skip current entry

            if Config.API_KEY in entry.data and entry.data.get(Config.API_KEY):
                # Verify it's for the requested source type
                if source_type in entry.data.get(Config.SOURCE_PRIORITY, []):
                    return entry.data.get(Config.API_KEY)
        return None
