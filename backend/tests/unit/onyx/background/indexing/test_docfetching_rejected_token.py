"""An indexing run whose source refused a personal index pair's token hands
the user's connection to report_rejected_token, so a revoked grant shows
Reconnect after one run, not after the 5 errors that set the pair INVALID."""

from unittest.mock import patch

import pytest

from onyx.background.indexing import run_docfetching
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    CredentialInvalidError,
)
from onyx.connectors.personal_index.token_source import (
    RejectedTokenKind,
    TokenRefreshPendingError,
)


@pytest.mark.parametrize(
    "error, connection_id, expected",
    [
        (CredentialExpiredError("401"), 5, RejectedTokenKind.EXPIRED),
        (CredentialInvalidError("scope"), 5, RejectedTokenKind.INVALID),
        (TokenRefreshPendingError("pending"), 5, None),
        (ConnectorValidationError("config"), 5, None),
        # Not a personal index credential.
        (CredentialExpiredError("401"), None, None),
    ],
)
def test_report_rejected_token(
    error: Exception, connection_id: int | None, expected: RejectedTokenKind | None
) -> None:
    with (
        patch.object(run_docfetching, "report_rejected_token") as report,
        patch.object(run_docfetching, "get_current_tenant_id", return_value="t"),
    ):
        run_docfetching._report_rejected_token(error, connection_id)

    if expected is None:
        report.assert_not_called()
    else:
        report.assert_called_once_with("t", expected, connection_id=connection_id)
