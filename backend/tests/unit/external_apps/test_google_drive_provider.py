"""The Google Drive built-in provider: full read/write, Onyx-managed, and its
action catalog matches the request paths the bundled ``gdrive_api.py`` helper
calls. Reads are auto-approved (ALWAYS); mutations default to ASK."""

from __future__ import annotations

from onyx.db.enums import ActionPolicy, ExternalAppType
from onyx.external_apps.providers.actions import RestRoute, path_matches
from onyx.external_apps.providers.base import OnyxManagedExtApp
from onyx.external_apps.providers.google_drive import (
    GoogleDriveAction,
    GoogleDriveProvider,
)
from onyx.external_apps.providers.registry import PROVIDERS

_READ_ACTIONS = {
    GoogleDriveAction.FILES_READ,
    GoogleDriveAction.FILES_EXPORT,
    GoogleDriveAction.DRIVES_READ,
    GoogleDriveAction.DOCS_READ,
    GoogleDriveAction.SHEETS_READ,
    GoogleDriveAction.SLIDES_READ,
}


def _provider() -> GoogleDriveProvider:
    provider = PROVIDERS[ExternalAppType.GOOGLE_DRIVE]
    assert isinstance(provider, GoogleDriveProvider)
    return provider


def test_registered_as_managed_drive_provider() -> None:
    provider = _provider()
    assert isinstance(provider, OnyxManagedExtApp)
    assert provider.spec.app_type == ExternalAppType.GOOGLE_DRIVE


def test_scope_and_patterns_cover_read_and_upload() -> None:
    spec = _provider().spec
    assert spec.oauth.scope == "https://www.googleapis.com/auth/drive"
    assert spec.descriptor.upstream_url_patterns == [
        "https://www\\.googleapis\\.com/drive/.*",
        "https://www\\.googleapis\\.com/upload/drive/.*",
        "https://docs\\.googleapis\\.com/.*",
        "https://sheets\\.googleapis\\.com/.*",
        "https://slides\\.googleapis\\.com/.*",
    ]
    assert spec.descriptor.auth_template == {"Authorization": "Bearer {access_token}"}


def test_reads_always_writes_ask() -> None:
    """Reads are auto-approved; every mutation defaults to ASK so the egress gate
    prompts the user. GET rules belong only to read actions and vice versa."""
    for endpoint in _provider().spec.endpoint_catalog:
        methods = {r.method for r in endpoint.matches if isinstance(r, RestRoute)}
        if endpoint.id in _READ_ACTIONS:
            assert endpoint.default_policy == ActionPolicy.ALWAYS
            assert methods == {"GET"}
        else:
            assert endpoint.default_policy == ActionPolicy.ASK
            assert "GET" not in methods


def test_managed_credential_keys_match_required_fields() -> None:
    provider = _provider()
    required = {f.key for f in provider.spec.descriptor.required_org_credential_fields}
    assert set(provider.managed_org_credentials) == required


def test_catalog_recognises_helper_request_paths() -> None:
    """Each path the helper actually hits must be claimed by exactly one action,
    so per-action policy resolution can't silently misfire."""
    routes = [
        (rule.method, rule.path)
        for endpoint in _provider().spec.endpoint_catalog
        for rule in endpoint.matches
        if isinstance(rule, RestRoute)
    ]

    helper_calls = [
        ("GET", "/drive/v3/files"),
        ("GET", "/drive/v3/files/ABC123"),
        ("GET", "/drive/v3/files/ABC123/export"),
        ("GET", "/drive/v3/drives"),
        ("POST", "/drive/v3/files"),
        ("POST", "/upload/drive/v3/files"),
        ("PATCH", "/drive/v3/files/ABC123"),
        ("PATCH", "/upload/drive/v3/files/ABC123"),
        ("DELETE", "/drive/v3/files/ABC123"),
        ("GET", "/v1/documents/ABC123"),
        ("POST", "/v1/documents"),
        ("POST", "/v1/documents/ABC123:batchUpdate"),
        ("GET", "/v4/spreadsheets/ABC123"),
        ("GET", "/v4/spreadsheets/ABC123/values/Sheet1%21A1%3AC10"),
        ("POST", "/v4/spreadsheets"),
        ("PUT", "/v4/spreadsheets/ABC123/values/Sheet1%21A1"),
        ("POST", "/v4/spreadsheets/ABC123/values/Sheet1:append"),
        ("POST", "/v4/spreadsheets/ABC123/values/Sheet1%21A2:clear"),
        ("POST", "/v4/spreadsheets/ABC123:batchUpdate"),
        ("GET", "/v1/presentations/ABC123"),
        ("GET", "/v1/presentations/ABC123/pages/p1"),
        ("POST", "/v1/presentations"),
        ("POST", "/v1/presentations/ABC123:batchUpdate"),
    ]
    for method, path in helper_calls:
        matched = [r for r in routes if r[0] == method and path_matches(r[1], path)]
        assert len(matched) == 1, f"{method} {path} matched {matched}, expected one"
