import logging
import asyncio
from typing import List, Dict, Any, Optional, Set

# Import BasePriceAPI from its specific module
from ..api.base.base_price_api import BasePriceAPI
from ..const.errors import PriceFetchError
from ..const.network import Network

_LOGGER = logging.getLogger(__name__)


class FallbackManager:
    """Manages fetching data with fallback logic and exponential timeout."""

    def __init__(self) -> None:
        """Initialize the fallback manager."""
        # Sources whose error is in the log, until they work again
        self._logged_errors: Set[str] = set()

    async def fetch_with_fallback(
        self,
        api_instances: List[BasePriceAPI],
        area: str,
        reference_time: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Try API sources in priority order with exponential timeout backoff.

        Implements exponential timeout strategy per source:
            - Attempt 1: 5 seconds
            - Attempt 2: 15 seconds (5s × 3)
            - Attempt 3: 45 seconds (15s × 3)

        Total max time per source: 5s + 15s + 45s = 65 seconds

        Args:
            api_instances: List of API instances to try in priority order
            area: Area code for the fetch
            reference_time: Optional reference time for the fetch
            session: Optional aiohttp session

        Returns:
            Standardized price data dict or None if all sources failed
        """
        attempted_sources = []
        last_exception = None

        if not api_instances:
            _LOGGER.warning(f"No API sources configured for area {area}")
            return None

        for api_instance in api_instances:
            source_name = getattr(
                api_instance, "source_type", type(api_instance).__name__
            )
            attempted_sources.append(source_name)

            # Try each source with exponential backoff
            for attempt in range(Network.Defaults.RETRY_COUNT):
                # Calculate timeout: base × (multiplier ^ attempt)
                # No cap - let it grow naturally (5s, 15s, 45s)
                timeout = Network.Defaults.RETRY_BASE_TIMEOUT * (
                    Network.Defaults.RETRY_TIMEOUT_MULTIPLIER**attempt
                )

                try:
                    _LOGGER.debug(
                        f"[{area}] Trying '{source_name}' attempt {attempt + 1}/{Network.Defaults.RETRY_COUNT} "
                        f"(timeout: {timeout}s)"
                    )

                    # Wrap the API call with timeout
                    data = await asyncio.wait_for(
                        api_instance.fetch_raw_data(
                            area=area, session=session, reference_time=reference_time
                        ),
                        timeout=timeout,
                    )

                    # Check if we got valid data
                    if data and isinstance(data, dict) and data.get("raw_data"):
                        _LOGGER.debug(
                            f"[{area}] ✓ '{source_name}' succeeded "
                            f"(attempt {attempt + 1}, {timeout}s timeout)"
                        )
                        data["data_source"] = source_name
                        data["attempted_sources"] = attempted_sources
                        self._logged_errors.discard(source_name)
                        return data
                    else:
                        _LOGGER.debug(
                            f"[{area}] '{source_name}' returned no data "
                            f"(attempt {attempt + 1}/{Network.Defaults.RETRY_COUNT})"
                        )
                        last_exception = PriceFetchError(
                            f"Source {source_name} returned no raw data"
                        )
                        break

                except asyncio.TimeoutError:
                    _LOGGER.debug(
                        f"[{area}] '{source_name}' timeout after {timeout}s "
                        f"(attempt {attempt + 1}/{Network.Defaults.RETRY_COUNT})"
                    )
                    last_exception = PriceFetchError(
                        f"Source {source_name} timeout after {timeout}s"
                    )
                    if attempt < Network.Defaults.RETRY_COUNT - 1:
                        # Not last attempt, retry immediately with higher timeout
                        continue
                    else:
                        _LOGGER.debug(
                            f"[{area}] ✗ '{source_name}' failed all {Network.Defaults.RETRY_COUNT} attempts "
                            f"(timeouts: 5s, 15s, 45s)"
                        )
                        break

                except Exception as e:
                    _LOGGER.log(
                        (
                            logging.DEBUG
                            if source_name in self._logged_errors
                            else logging.WARNING
                        ),
                        "[%s] '%s' failed: %s",
                        area,
                        source_name,
                        e,
                    )
                    self._logged_errors.add(source_name)
                    _LOGGER.debug("The error of '%s'", source_name, exc_info=True)
                    last_exception = e
                    # On unexpected error, don't retry this source, move to next
                    break

            # Continue to next source in priority list

        # All sources failed
        _LOGGER.debug(
            f"[{area}] All sources failed to provide data. "
            f"Attempted: {', '.join(attempted_sources)}. "
            f"Last error: {last_exception}"
        )
        return {
            "attempted_sources": attempted_sources,
            "error": last_exception,
            "has_data": False,
        }
