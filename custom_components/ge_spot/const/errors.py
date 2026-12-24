"""Error message constants for GE-Spot integration."""


class ErrorDetails:
    """Detailed error messages for specific error codes."""

    @staticmethod
    def get_message(error_code: str, **kwargs) -> str:
        """Get formatted error message for an error code.

        Args:
            error_code: Error code from Errors class
            **kwargs: Format parameters for the message

        Returns:
            Formatted error message
        """
        messages = {
            Errors.NO_SOURCES_CONFIGURED: "No API sources configured for area {area}. Check that the area code is valid and supported.",
            Errors.ALL_SOURCES_DISABLED: "All {count} API source(s) temporarily disabled due to recent failures. Next retry: {next_check}.",
            Errors.INVALID_AREA_CODE: "Area code '{area}' is not valid. Please select a supported area from the configuration.",
            Errors.VALIDATION_FAILED: "Data validation failed: {reason}",
            Errors.INCOMPLETE_DATA: "Parser returned incomplete data: {details}",
            Errors.NO_DATA: "No price data available",
            Errors.RATE_LIMITED: "Rate limited, using cached data",
        }

        template = messages.get(error_code, "Error: {error_code}")
        try:
            return template.format(error_code=error_code, **kwargs)
        except KeyError:
            # Missing format parameter, return with available params
            return f"{error_code}: {kwargs}"


class Errors:
    """Error code constants."""

    API_ERROR = "api_error"
    NO_DATA = "no_data"
    INVALID_DATA = "invalid_data"
    RATE_LIMITED = "rate_limited"

    # Source availability errors (v1.4.0+)
    NO_SOURCES_CONFIGURED = "no_sources_configured"  # Permanent: area not supported
    ALL_SOURCES_DISABLED = (
        "all_sources_disabled"  # Temporary: all failed, waiting for cooldown
    )
    INVALID_AREA_CODE = "invalid_area_code"  # Permanent: invalid area in config

    # Validation errors (v1.4.0+)
    VALIDATION_FAILED = "validation_failed"  # Data validation failed
    INCOMPLETE_DATA = "incomplete_data"  # Parser returned incomplete data


# Custom Exception Classes
class PriceFetchError(Exception):
    """Custom exception for errors during price fetching."""
