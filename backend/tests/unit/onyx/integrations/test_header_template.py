"""Saved header templates refuse headers that would change where a request goes."""

import pytest
from pydantic import ValidationError

from onyx.db.enums import IntegrationAuthMode
from onyx.db.models import Integration
from onyx.integrations import service
from onyx.integrations.connection_models import ConnectionSecret
from onyx.integrations.connections import credential_fields_json, render_headers
from onyx.server.features.integrations.models import IntegrationUpdate
from onyx.server.features.mcp.models import MCPAuthTemplate


@pytest.mark.parametrize(
    "headers",
    [{"Host": "internal.example.com"}, {"Bad Name": "x"}, {"X-A": "1", "x-a": "2"}],
)
def test_saved_templates_refuse_bad_header_names(headers: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        IntegrationUpdate(auth_mode=IntegrationAuthMode.SHARED, header_template=headers)
    with pytest.raises(ValidationError):
        MCPAuthTemplate(headers=headers)


def test_render_headers_drops_a_host_header() -> None:
    assert render_headers(
        {"host": "internal.example.com", "X-Key": "{api_key}"},
        ConnectionSecret(
            headers={"Host": "other.example.com"}, fields={"api_key": "k"}
        ),
    ) == {"X-Key": "k"}


@pytest.mark.parametrize(
    "stored_label, label",
    [(None, "API Key"), ("api key", "API Key"), ("Weather key", "Weather key")],
)
def test_a_key_field_reads_in_plain_words(stored_label: str | None, label: str) -> None:
    integration = Integration(
        header_template={"Authorization": "Bearer {api_key}"},
        credential_fields=[{"key": "api_key", "label": stored_label}]
        if stored_label
        else None,
    )

    assert [field.label for field in service._credential_fields(integration)] == [label]
    assert credential_fields_json(None, {"X-Token": "{access_token}"}) == [
        {"key": "access_token", "label": "Access Token", "secret": True}
    ]
