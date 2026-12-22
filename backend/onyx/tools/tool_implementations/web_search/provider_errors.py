import requests

_MAX_DETAIL_CHARS = 300
_TRANSIENT_CLIENT_STATUSES = frozenset({408, 429})
# Providers name the reason under one of these keys, sometimes one level down
# (for example `{"error": {"message": ...}}`).
_DETAIL_KEYS = ("error", "message", "detail")


def _json_error_text(payload: object) -> str | None:
    if isinstance(payload, str):
        return payload.strip() or None
    if isinstance(payload, dict):
        for key in _DETAIL_KEYS:
            found = _json_error_text(payload.get(key))
            if found:
                return found
    return None


class WebProviderHTTPError(requests.HTTPError):
    """A web search or web content provider answered with an error status.

    The message names the provider, the status and the provider's own reason,
    for example `Serper returned HTTP 400: Not enough credits`. It never
    contains the request URL, because some providers take the API key as a
    query parameter.
    """

    def __init__(self, provider: str, response: requests.Response) -> None:
        self.status_code = response.status_code
        try:
            detail = _json_error_text(response.json())
        except ValueError:
            detail = None
        detail = " ".join((detail or response.text or "").split()) or "no details"
        if len(detail) > _MAX_DETAIL_CHARS:
            detail = detail[:_MAX_DETAIL_CHARS] + "..."
        self.detail = detail
        super().__init__(
            f"{provider} returned HTTP {self.status_code}: {detail}",
            response=response,
        )

    @property
    def transient(self) -> bool:
        return self.status_code in _TRANSIENT_CLIENT_STATUSES or self.status_code >= 500


def raise_for_provider_status(provider: str, response: requests.Response) -> None:
    if response.status_code >= 400:
        raise WebProviderHTTPError(provider, response)


def is_retryable_provider_error(error: BaseException) -> bool:
    """`retry_if` for provider calls: a rejected request fails the same way
    again, so only transient statuses and other errors are retried."""
    return not isinstance(error, WebProviderHTTPError) or error.transient
