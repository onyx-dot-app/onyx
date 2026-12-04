"""Error details: the HTTP response an error carries, without the query
string, and a stack trace only when the cause is unknown."""

import pytest
import requests

from onyx.connectors.capability_checks import models
from onyx.connectors.capability_checks.generic_row import generic_row_error
from onyx.connectors.capability_checks.models import (
    MAX_RESPONSE_EXCERPT_CHARS,
    CheckErrorDetail,
    CheckErrorKind,
    check_error_detail,
    check_error_kind,
    credential_strings,
)
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    InsufficientPermissionsError,
    SourceApiError,
    UnexpectedValidationError,
)
from onyx.utils.url import SSRFException


def _http_error(status: int, url: str, body: str) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    response.url = url
    response._content = body.encode()
    response.request = requests.Request("GET", url).prepare()
    return requests.HTTPError(f"HTTP {status}", response=response)


def _detail(error: Exception) -> CheckErrorDetail | None:
    return check_error_detail(error, check_error_kind(error), [])


def test_a_mapped_http_error_keeps_the_response_but_not_the_query() -> None:
    http_error = _http_error(
        403, "https://acme.atlassian.net/wiki/rest/api/space?token=secret", "Denied."
    )
    try:
        raise InsufficientPermissionsError("No permission.") from http_error
    except InsufficientPermissionsError as error:
        detail = check_error_detail(error, CheckErrorKind.PERMISSION, [])

    assert detail == CheckErrorDetail(
        status_code=403,
        request="GET acme.atlassian.net/wiki/rest/api/space",
        response_excerpt="Denied.",
    )


def test_a_source_api_error_gives_its_response() -> None:
    api_error = SourceApiError(
        "HTTP 404",
        status_code=404,
        method="GET",
        url="https://jira.acme.com/rest/api/2/project/ENG",
        body="x" * (MAX_RESPONSE_EXCERPT_CHARS * 2),
    )
    try:
        raise UnexpectedValidationError("Unexpected Jira response.") from api_error
    except UnexpectedValidationError as error:
        detail = check_error_detail(error, CheckErrorKind.INVALID, [])

    assert detail is not None
    assert detail.status_code == 404
    assert detail.request == "GET jira.acme.com/rest/api/2/project/ENG"
    assert detail.response_excerpt == "x" * MAX_RESPONSE_EXCERPT_CHARS
    assert detail.stack_trace is None


def test_an_error_raised_while_handling_one_keeps_its_response() -> None:
    http_error = _http_error(401, "https://jira.acme.com/rest/api/2/myself", "No.")
    try:
        try:
            raise http_error
        except requests.HTTPError:
            raise InsufficientPermissionsError("Jira rejected the token.")
    except InsufficientPermissionsError as error:
        detail = check_error_detail(error, CheckErrorKind.PERMISSION, [])

    assert detail == CheckErrorDetail(
        status_code=401,
        request="GET jira.acme.com/rest/api/2/myself",
        response_excerpt="No.",
    )


def test_a_suppressed_context_gives_no_response() -> None:
    try:
        try:
            raise _http_error(401, "https://jira.acme.com/rest/api/2/myself", "No.")
        except requests.HTTPError:
            raise InsufficientPermissionsError("Jira rejected the token.") from None
    except InsufficientPermissionsError as error:
        detail = check_error_detail(error, CheckErrorKind.PERMISSION, [])

    assert detail is None


def test_an_error_chain_with_a_cycle_ends() -> None:
    first = InsufficientPermissionsError("First.")
    second = InsufficientPermissionsError("Second.")
    first.__context__ = second
    second.__context__ = first

    assert check_error_detail(first, CheckErrorKind.PERMISSION, []) is None


def test_an_unknown_cause_keeps_a_stack_trace() -> None:
    detail = _detail(RuntimeError("Boom."))

    assert detail is not None
    assert detail.status_code is None
    assert detail.stack_trace is not None
    assert "RuntimeError: Boom." in detail.stack_trace


def test_a_known_cause_without_a_response_has_no_detail() -> None:
    assert _detail(InsufficientPermissionsError("No scope.")) is None


def test_credential_values_and_url_queries_are_redacted() -> None:
    secrets = credential_strings(
        {"token": "sk-secret-value", "nested": {"refresh": "rt-secret-value"}}
    )
    http_error = _http_error(
        500,
        "https://api.example.com/v1/items?key=sk-secret-value",
        "Bad token sk-secret-value and rt-secret-value.",
    )
    try:
        raise RuntimeError(
            "Failed: https://api.example.com/v1/items?key=sk-secret-value"
        ) from http_error
    except RuntimeError as error:
        detail = check_error_detail(error, CheckErrorKind.UNEXPECTED, secrets)

    assert detail is not None
    assert detail.response_excerpt == "Bad token [REDACTED] and [REDACTED]."
    assert detail.stack_trace is not None
    assert "sk-secret-value" not in detail.stack_trace
    assert "rt-secret-value" not in detail.stack_trace
    assert "?key=" not in detail.stack_trace


def test_urls_keep_only_host_and_path_whatever_their_form() -> None:
    try:
        raise RuntimeError(
            "Tried HTTPS://user:pw@api.example.com:8443/v1/items;p=1?k=v#f "
            "and ftp://admin:pw@files.example.com/x and http://bad:port/y"
        )
    except RuntimeError as error:
        detail = check_error_detail(error, CheckErrorKind.UNEXPECTED, [])

    assert detail is not None and detail.stack_trace is not None
    assert "api.example.com:8443/v1/items " in detail.stack_trace
    assert "files.example.com/x" in detail.stack_trace
    for leaked in ("user:pw", "admin:pw", "p=1", "k=v", "#f", "bad:port"):
        assert leaked not in detail.stack_trace


def test_a_secret_at_the_excerpt_cut_is_still_redacted() -> None:
    secret = "sk-secret-value-that-is-long"
    body = "x" * (MAX_RESPONSE_EXCERPT_CHARS - 5) + secret
    try:
        raise UnexpectedValidationError("Bad.") from SourceApiError(
            "HTTP 500", status_code=500, body=body
        )
    except UnexpectedValidationError as error:
        detail = check_error_detail(error, CheckErrorKind.INVALID, [secret])

    assert detail is not None and detail.response_excerpt is not None
    assert detail.response_excerpt.endswith("[REDA")
    assert "sk-se" not in detail.response_excerpt


def test_a_url_that_does_not_parse_is_replaced() -> None:
    detail = _detail(RuntimeError("Tried http://[::1/path?token=t and more"))

    assert detail is not None and detail.stack_trace is not None
    assert "[URL]" in detail.stack_trace
    assert "token=t" not in detail.stack_trace


def test_parameters_of_every_path_segment_are_removed() -> None:
    detail = _detail(
        RuntimeError("Tried https://api.example.com/a;jsessionid=s1/b;token=s2/c")
    )

    assert detail is not None and detail.stack_trace is not None
    assert "api.example.com/a/b/c" in detail.stack_trace
    assert "s1" not in detail.stack_trace
    assert "s2" not in detail.stack_trace


def test_a_secret_at_the_redaction_bound_is_not_kept_in_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Redacting the long URL makes the text short, so the bound reaches the
    # excerpt.
    monkeypatch.setattr(models, "_MAX_REDACTED_BODY_CHARS", 1000)
    secret = "sk-secret-value-that-is-long"
    prefix = "https://api.example.com/x?q=" + "a" * 966 + " "
    # The bound splits the secret.
    assert len(prefix) == 995
    body = prefix + secret
    try:
        raise UnexpectedValidationError("Bad.") from SourceApiError(
            "HTTP 500", status_code=500, body=body
        )
    except UnexpectedValidationError as error:
        detail = check_error_detail(error, CheckErrorKind.INVALID, [secret])

    assert detail is not None and detail.response_excerpt is not None
    assert detail.response_excerpt == "api.example.com/x "


def test_a_source_api_error_without_a_response_gives_its_cause() -> None:
    http_error = _http_error(503, "https://api.example.com/v1/items", "Down.")
    source_error = SourceApiError("Failed.", status_code=None)
    source_error.__cause__ = http_error
    try:
        raise UnexpectedValidationError("Bad.") from source_error
    except UnexpectedValidationError as error:
        detail = check_error_detail(error, CheckErrorKind.INVALID, [])

    assert detail == CheckErrorDetail(
        status_code=503,
        request="GET api.example.com/v1/items",
        response_excerpt="Down.",
    )


def _wrapped_refusal() -> Exception:
    try:
        raise SSRFException(
            "Access to internal/private IP address '10.0.0.5' is not allowed."
        )
    except SSRFException as refusal:
        try:
            raise UnexpectedValidationError("The probe failed.") from refusal
        except UnexpectedValidationError as wrapped:
            return wrapped


@pytest.mark.parametrize(
    "error",
    [
        SSRFException(
            "Access to internal/private IP address '10.0.0.5' is not allowed."
        ),
        _wrapped_refusal(),
    ],
    ids=["refusal", "wrapped_refusal"],
)
def test_an_address_the_security_settings_refuse_is_a_settings_error(
    error: Exception,
) -> None:
    row_error = generic_row_error(error)

    assert check_error_kind(error) == CheckErrorKind.INVALID
    assert type(row_error) is ConnectorValidationError
    assert row_error.summary == "Address blocked by security settings"
