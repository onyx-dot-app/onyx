"""Tests for the stored failure-message cap in create_index_attempt_error."""

from unittest.mock import MagicMock

from onyx.connectors.models import ConnectorFailure, DocumentFailure
from onyx.db.index_attempt import (
    MAX_INDEX_ATTEMPT_ERROR_MESSAGE_CHARS,
    create_index_attempt_error,
)


def test_create_index_attempt_error_caps_message_with_suffix() -> None:
    message = "x" * (MAX_INDEX_ATTEMPT_ERROR_MESSAGE_CHARS * 3)
    mock_session = MagicMock()

    create_index_attempt_error(
        index_attempt_id=1,
        connector_credential_pair_id=1,
        failure=ConnectorFailure(
            failed_document=DocumentFailure(document_id="doc"),
            failure_message=message,
        ),
        db_session=mock_session,
    )

    stored: str = mock_session.add.call_args.args[0].failure_message
    assert len(stored) <= MAX_INDEX_ATTEMPT_ERROR_MESSAGE_CHARS
    kept = stored.index("...")
    assert stored.endswith(f"... [{len(message) - kept} chars truncated]")
