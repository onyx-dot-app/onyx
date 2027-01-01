"""The generic row: what a source without named checks shows for its legacy
``validate_connector_settings`` probe. The fallback check and the
blocking-validation recorder both build it here, so a draft run and a stored
report show the same row.

Import-light, like the recorder: no registry, runner or factory imports.
"""

import socket
from collections.abc import Iterator

import requests

from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
    InsufficientPermissionsError,
    RateLimitedValidationError,
    SourceApiError,
    UnexpectedValidationError,
    UnreachableValidationError,
    ValidationError,
)
from onyx.connectors.models import CheckRowText
from onyx.utils.url import HostnameResolutionError, SSRFException

GENERIC_CHECK_NAME = "Test connection"
GENERIC_PASS_LINE = "Connected"

_UNAUTHORIZED = 401
_FORBIDDEN = 403
_NOT_FOUND = 404
_TOO_MANY_REQUESTS = 429
_UNREACHABLE_ERRORS: tuple[type[Exception], ...] = (
    requests.ConnectionError,
    requests.Timeout,
    ConnectionError,
    TimeoutError,
    socket.gaierror,
    HostnameResolutionError,
)
# The source or its gateway is busy or down: the request was not judged.
_UNAVAILABLE_STATUSES = frozenset({_TOO_MANY_REQUESTS, 502, 503, 504})


_REJECTED_ROW = CheckRowText(
    summary="Sign-in rejected",
    description=(
        "The source rejected the account's credential.\n"
        "Update the credential in the account, then re-run."
    ),
)
_DENIED_ROW = CheckRowText(
    summary="No permission for the connector",
    description=(
        "The credential signs in, but lacks a permission the connector needs.\n"
        "Give the account that permission, then re-run."
    ),
)
_NOT_FOUND_ROW = CheckRowText(
    summary="Not found at the source",
    description=(
        "The source found nothing at the configured address or ID.\n"
        "Correct the connector settings, then re-run."
    ),
)
_SETTINGS_ROW = CheckRowText(
    summary="Settings not accepted",
    description=(
        "The source did not accept the connector settings.\n"
        "Read the error details, then correct the settings."
    ),
)
_RATE_LIMITED_ROW = CheckRowText(
    summary="Rate limited by the source",
    description=(
        "The source limited the number of requests.\nWait a minute, then re-run."
    ),
)
_UNREACHABLE_ROW = CheckRowText(
    summary="Cannot reach the source",
    description=(
        "Onyx could not connect to the source.\n"
        "Check the address in the settings, then re-run."
    ),
)
_BLOCKED_ROW = CheckRowText(
    summary="Address blocked by security settings",
    description=(
        "The SSRF Protection setting does not let Onyx connect to this address.\n"
        "Use a public address, or ask an admin to change SSRF Protection."
    ),
)
_UNEXPECTED_ROW = CheckRowText(
    summary="Unexpected response from the source",
    description=(
        "The source answered in a way the check does not know.\n"
        "Re-run the checks. If it repeats, share the error details with support."
    ),
)


def _exception_chain(error: BaseException) -> Iterator[BaseException]:
    """``error`` and the exceptions behind it. The chain follows the cause,
    else the context the traceback would show, and stops at a cycle."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )


def _http_response(
    error: BaseException,
) -> SourceApiError | requests.Response | None:
    # A source error without response data can wrap the HTTP error.
    if isinstance(error, SourceApiError) and (
        error.status_code is not None or error.url is not None or error.body
    ):
        return error
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return error.response
    return None


def http_response_in_chain(
    error: BaseException,
) -> SourceApiError | requests.Response | None:
    """The first source error with response data, or HTTP response, in the
    chain."""
    for current in _exception_chain(error):
        response = _http_response(current)
        if response is not None:
            return response
    return None


def ssrf_refusal_in_chain(error: BaseException) -> bool:
    """Whether the security settings refused a destination anywhere in the
    chain. A name that does not resolve is not a refusal."""
    return any(
        isinstance(current, SSRFException)
        and not isinstance(current, HostnameResolutionError)
        for current in _exception_chain(error)
    )


def is_source_unavailable(error: BaseException) -> bool:
    """Whether ``error`` only says that the source gave no usable answer: no
    connection, a timeout, a rate limit or a gateway error. Nothing is proved
    about the credential or the settings then.

    The outermost error in the chain that tells decides. A refusal that is
    raised while a connection error is handled stays a refusal, and a lost
    connection while a refusal is handled is an unavailable source. A plain
    ``ConnectorValidationError`` does not tell: connectors also wrap a
    connection error in it."""
    if ssrf_refusal_in_chain(error):
        return False
    for current in _exception_chain(error):
        if isinstance(
            current,
            (
                CredentialExpiredError,
                CredentialInvalidError,
                InsufficientPermissionsError,
            ),
        ):
            return False
        response = _http_response(current)
        if response is not None and response.status_code is not None:
            return response.status_code in _UNAVAILABLE_STATUSES
        if isinstance(current, _UNREACHABLE_ERRORS):
            return True
    return False


def _http_status(error: BaseException) -> int | None:
    response = http_response_in_chain(error)
    return response.status_code if response is not None else None


def _with_status(row: CheckRowText, status: int | None) -> CheckRowText:
    """Adds the HTTP status to the row's first description line."""
    if status is None:
        return row
    first, newline, rest = row.description.partition("\n")
    return CheckRowText(
        summary=row.summary, description=f"{first} (HTTP {status}){newline}{rest}"
    )


_ROW_BY_TYPED_CLASS: tuple[tuple[type[ValidationError], CheckRowText], ...] = (
    (RateLimitedValidationError, _RATE_LIMITED_ROW),
    (UnreachableValidationError, _UNREACHABLE_ROW),
    (CredentialExpiredError, _REJECTED_ROW),
    (CredentialInvalidError, _REJECTED_ROW),
    (InsufficientPermissionsError, _DENIED_ROW),
)


_TYPED_BY_STATUS: dict[int, tuple[type[ValidationError], CheckRowText]] = {
    _TOO_MANY_REQUESTS: (RateLimitedValidationError, _RATE_LIMITED_ROW),
    _UNAUTHORIZED: (CredentialInvalidError, _REJECTED_ROW),
    _FORBIDDEN: (InsufficientPermissionsError, _DENIED_ROW),
    _NOT_FOUND: (ConnectorValidationError, _NOT_FOUND_ROW),
}


def _typed(
    error: Exception, status: int | None
) -> tuple[type[ValidationError], CheckRowText]:
    """The error's class and row. A typed error keeps its class: its HTTP
    status can only narrow it to a subclass, so the blocking validation that
    raises it reaches the same outcome. An untyped error gets its class from
    its HTTP status."""
    if ssrf_refusal_in_chain(error):
        return ConnectorValidationError, _BLOCKED_ROW
    if isinstance(error, ValidationError):
        for typed_class, row in _ROW_BY_TYPED_CLASS:
            if isinstance(error, typed_class):
                return typed_class, row
        narrowed = _TYPED_BY_STATUS.get(status) if status is not None else None
        if narrowed is not None and issubclass(narrowed[0], type(error)):
            return narrowed
        if isinstance(error, ConnectorValidationError):
            return ConnectorValidationError, _SETTINGS_ROW
        return UnexpectedValidationError, _UNEXPECTED_ROW
    if status == _TOO_MANY_REQUESTS:
        return RateLimitedValidationError, _RATE_LIMITED_ROW
    if isinstance(error, _UNREACHABLE_ERRORS):
        return UnreachableValidationError, _UNREACHABLE_ROW
    if status is not None and status in _TYPED_BY_STATUS:
        return _TYPED_BY_STATUS[status]
    return UnexpectedValidationError, _UNEXPECTED_ROW


def generic_row_error(error: Exception) -> ValidationError:
    """The validation error the generic row shows for a legacy probe's
    error, with its line and description. ``message`` keeps the probe's own
    text for Error Details. An error that already gives its row is kept."""
    if isinstance(error, ValidationError) and error.summary is not None:
        return error
    status = _http_status(error)
    error_class, row = _typed(error, status)
    row = _with_status(row, status)
    return error_class(str(error), summary=row.summary, description=row.description)
