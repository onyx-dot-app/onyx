"""A failed validation in the mock-credential create flow must remove the
connector and credential rows it already committed, or the name stays taken."""

from unittest.mock import MagicMock, patch

import pytest

from onyx.connectors.exceptions import (
    ConnectorValidationError,
    UnexpectedValidationError,
)
from onyx.db.enums import AccessType
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.documents import connector as connector_server
from onyx.server.documents.models import (
    ConnectorUpdateRequest,
    DocumentSource,
    InputType,
    ObjectCreationIdResponse,
)


@pytest.fixture
def request_data() -> ConnectorUpdateRequest:
    return ConnectorUpdateRequest(
        name="sharepoint-retry",
        source=DocumentSource.SHAREPOINT,
        input_type=InputType.POLL,
        connector_specific_config={"sites": []},
        refresh_freq=None,
        prune_freq=None,
        indexing_start=None,
        access_type=AccessType.PUBLIC,
        groups=[],
    )


@pytest.fixture
def stubbed_creation(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    stubs = {
        "assert_within_scope": MagicMock(),
        "create_connector": MagicMock(return_value=ObjectCreationIdResponse(id=7)),
        "create_credential": MagicMock(return_value=MagicMock(id=9)),
        "validate_ccpair_for_user": MagicMock(
            side_effect=ConnectorValidationError("no access to graph api")
        ),
        "discard_credential_if_unpaired": MagicMock(),
        "discard_connector_if_unpaired": MagicMock(return_value=True),
    }
    for name, stub in stubs.items():
        monkeypatch.setattr(connector_server, name, stub)
    return stubs


def test_failed_validation_removes_both_rows(
    request_data: ConnectorUpdateRequest, stubbed_creation: dict[str, MagicMock]
) -> None:
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        connector_server.create_connector_with_mock_credential(
            connector_data=request_data, user=MagicMock(), db_session=db_session
        )

    assert raised.value.error_code == OnyxErrorCode.CONNECTOR_VALIDATION_FAILED
    assert "no access to graph api" in raised.value.detail
    stubbed_creation["discard_connector_if_unpaired"].assert_called_once_with(
        db_session, 7
    )
    stubbed_creation["discard_credential_if_unpaired"].assert_called_once_with(
        db_session, 9
    )


def test_duplicate_name_removes_nothing(
    request_data: ConnectorUpdateRequest, stubbed_creation: dict[str, MagicMock]
) -> None:
    stubbed_creation["create_connector"].side_effect = ValueError(
        "Connector by this name already exists, duplicate naming not allowed."
    )

    with pytest.raises(OnyxError) as raised:
        connector_server.create_connector_with_mock_credential(
            connector_data=request_data, user=MagicMock(), db_session=MagicMock()
        )

    assert raised.value.error_code == OnyxErrorCode.INVALID_INPUT
    stubbed_creation["discard_connector_if_unpaired"].assert_not_called()
    stubbed_creation["discard_credential_if_unpaired"].assert_not_called()


def test_connector_paired_meanwhile_still_drops_the_mock_credential(
    request_data: ConnectorUpdateRequest, stubbed_creation: dict[str, MagicMock]
) -> None:
    stubbed_creation["discard_connector_if_unpaired"].return_value = False
    db_session = MagicMock()

    with pytest.raises(OnyxError):
        connector_server.create_connector_with_mock_credential(
            connector_data=request_data, user=MagicMock(), db_session=db_session
        )

    stubbed_creation["discard_credential_if_unpaired"].assert_called_once_with(
        db_session, 9
    )


def test_transient_validation_failure_also_frees_the_name(
    request_data: ConnectorUpdateRequest, stubbed_creation: dict[str, MagicMock]
) -> None:
    stubbed_creation[
        "validate_ccpair_for_user"
    ].side_effect = UnexpectedValidationError("source unreachable")
    db_session = MagicMock()

    with pytest.raises(OnyxError) as raised:
        connector_server.create_connector_with_mock_credential(
            connector_data=request_data, user=MagicMock(), db_session=db_session
        )

    assert raised.value.error_code == OnyxErrorCode.CONNECTOR_VALIDATION_FAILED
    stubbed_creation["discard_connector_if_unpaired"].assert_called_once_with(
        db_session, 7
    )


def test_a_connector_past_the_playground_cap_writes_nothing(
    request_data: ConnectorUpdateRequest, stubbed_creation: dict[str, MagicMock]
) -> None:
    """The cap is checked before the connector and credential rows exist."""
    refusal = OnyxError(OnyxErrorCode.RATE_LIMITED, "Your team has reached the cap.")
    with (
        patch.object(connector_server, "check_connector_cap", side_effect=refusal),
        pytest.raises(OnyxError) as raised,
    ):
        connector_server.create_connector_with_mock_credential(
            connector_data=request_data, user=MagicMock(), db_session=MagicMock()
        )
    assert raised.value.error_code == OnyxErrorCode.RATE_LIMITED
    stubbed_creation["create_connector"].assert_not_called()
    stubbed_creation["create_credential"].assert_not_called()


def test_the_caps_endpoint_reports_what_is_used() -> None:
    with (
        patch.object(connector_server, "IS_PLAYGROUND", True),
        patch.object(connector_server, "playground_cap", return_value=5),
        patch.object(connector_server, "count_connectors", return_value=2),
        patch.object(connector_server, "SITEMAP_PAGE_LIMIT", 200),
        patch.object(connector_server, "PLAYGROUND_CONNECTOR_FILE_MAX_MB", 100),
    ):
        caps = connector_server.get_playground_caps(MagicMock(), MagicMock())
    assert caps.connectors is not None
    assert (caps.connectors.used, caps.connectors.limit) == (2, 5)
    assert caps.sitemap_pages == 200
    assert caps.connector_file_mb == 100


def test_the_caps_endpoint_keeps_the_sitemap_limit_when_connectors_are_lifted() -> None:
    """Sales can lift a tenant's connector cap; the sitemap limit still applies."""
    with (
        patch.object(connector_server, "IS_PLAYGROUND", True),
        patch.object(connector_server, "playground_cap", return_value=None),
        patch.object(connector_server, "SITEMAP_PAGE_LIMIT", 200),
    ):
        caps = connector_server.get_playground_caps(MagicMock(), MagicMock())
    assert caps.connectors is None
    assert caps.sitemap_pages == 200


def test_the_caps_endpoint_is_empty_off_the_playground() -> None:
    with patch.object(connector_server, "IS_PLAYGROUND", False):
        caps = connector_server.get_playground_caps(MagicMock(), MagicMock())
    assert caps.connectors is None
    assert caps.sitemap_pages is None
    assert caps.connector_file_mb is None


def test_a_cap_reached_during_creation_removes_both_rows(
    request_data: ConnectorUpdateRequest, stubbed_creation: dict[str, MagicMock]
) -> None:
    """The insert enforces the cap inside its transaction; a refusal there
    leaves no connector or credential behind and answers the same 429."""
    from onyx.db.usage import UsageLimitExceededError, UsageType

    stubbed_creation["validate_ccpair_for_user"].side_effect = None
    refusal = OnyxError(OnyxErrorCode.RATE_LIMITED, "Your team has reached the cap.")
    db_session = MagicMock()
    with (
        patch.object(connector_server, "check_connector_cap"),
        patch.object(connector_server, "playground_cap", return_value=5),
        patch.object(
            connector_server,
            "add_credential_to_connector",
            side_effect=UsageLimitExceededError(UsageType.CONNECTORS, 6, 5),
        ) as add_pair,
        patch.object(connector_server, "refuse_usage", side_effect=refusal) as refuse,
        pytest.raises(OnyxError) as raised,
    ):
        connector_server.create_connector_with_mock_credential(
            connector_data=request_data, user=MagicMock(), db_session=db_session
        )
    assert raised.value.error_code == OnyxErrorCode.RATE_LIMITED
    assert add_pair.call_args.kwargs["connector_cap"] == 5
    refuse.assert_called_once()
    stubbed_creation["discard_connector_if_unpaired"].assert_called_once_with(
        db_session, 7
    )
    stubbed_creation["discard_credential_if_unpaired"].assert_called_once_with(
        db_session, 9
    )
